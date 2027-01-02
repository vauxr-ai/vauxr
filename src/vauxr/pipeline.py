"""Voice-turn pipeline — STT → LLM (direct or agent) → TTS → device audio.

Port of `src/pipeline.ts`. The two routing modes (openclaw-direct vs.
agent plugin) keep the Node port's exact behavior: direct mode uses the
final cumulative delta as the full reply; agent mode accumulates
incremental deltas through the idle segmenter and TTS queue.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import vauxr.devices.registry as registry
from vauxr.agents.reply_origin import Current, Delivery, ReplyOrigin, bind_reply_origin
from vauxr.config import get_config
from vauxr.devices.config import FollowUpMode
from vauxr.idle_segmenter import IdleSegmenter
from vauxr.protocol import encode_text_message
from vauxr.segment_queue import SegmentQueue
from vauxr.speech.store import Selection, get_store, resolve
from vauxr.speech.stt import transcribe
from vauxr.speech.tts import synthesize
from vauxr.speech.waking import (
    VOICE_ENGINE_WAKING_TIMEOUT_MESSAGE,
    VoiceEngineWakingError,
    bind_waking_context,
    ready_status_event,
    waking_status_event,
)
from vauxr.utils import make_binary_frame

if TYPE_CHECKING:

    from vauxr.agents.server import AgentServer
    from vauxr.plugins.connectors.openclaw.client import OpenClawClient

log = logging.getLogger("vauxr.pipeline")

_FOLLOW_UP_TAG = "[[follow_up]]"
_FOLLOW_UP_RE = re.compile(r"\s*\[\[follow_up\]\]\s*")
# Anti-hang backstop for awaiting the agent reply (WS turn-based path). NOT a
# latency budget — a slow local model (tens of seconds, even minutes) is fine
# and must not be cut off. Matches the device's 5-min response backstop and the
# realtime path; only fires if the agent/OpenClaw goes fully silent.
_AGENT_RESPONSE_TIMEOUT_S = 300.0
_ERROR_FALLBACK_TEXT = "Sorry, I couldn't reach the backend. Please try again later."
_awaiting_response_turns: dict[str, set[asyncio.Event]] = {}


@contextmanager
def _track_awaiting_response(device_id: str, abort: asyncio.Event) -> Iterator[None]:
    turns = _awaiting_response_turns.setdefault(device_id, set())
    turns.add(abort)
    try:
        yield
    finally:
        turns.discard(abort)
        if not turns:
            _awaiting_response_turns.pop(device_id, None)


def is_awaiting_agent_response(device_id: str, agent_server: AgentServer | None = None) -> bool:
    """Return True while a turn for device_id is awaiting an LLM/agent response."""
    turns = _awaiting_response_turns.get(device_id)
    if turns and any(not ev.is_set() for ev in turns):
        return True
    if agent_server is not None and agent_server.get_response_listener(device_id) is not None:
        return True
    return False


@dataclass(frozen=True)
class FollowUpResult:
    follow_up: bool
    reply_text: str


def strip_follow_up_tag(text: str) -> str:
    return _FOLLOW_UP_RE.sub(" ", text).strip()


def strip_follow_up_tag_inline(text: str) -> str:
    return _FOLLOW_UP_RE.sub(" ", text)


def resolve_follow_up(full_reply: str, mode: FollowUpMode) -> FollowUpResult:
    trimmed = full_reply.strip()
    if mode == "always":
        return FollowUpResult(follow_up=True, reply_text=strip_follow_up_tag(trimmed))
    if mode == "never":
        return FollowUpResult(follow_up=False, reply_text=strip_follow_up_tag(trimmed))
    # "auto"
    if _FOLLOW_UP_TAG in trimmed:
        return FollowUpResult(follow_up=True, reply_text=strip_follow_up_tag(trimmed))
    trimmed_end = trimmed.rstrip()
    if trimmed_end.endswith(("?", "？")):
        return FollowUpResult(follow_up=True, reply_text=trimmed)
    return FollowUpResult(follow_up=False, reply_text=trimmed)


def _follow_up_mode_for(device_id: str) -> FollowUpMode:
    mode = registry.get_config_for(device_id).get("follow_up_mode")
    return mode or "auto"


# --- WS helpers (the WS type is opaque; we duck-type on .send_str / .send_bytes / .closed) ---


async def _send_json(ws: Any, obj: dict[str, Any]) -> None:
    if getattr(ws, "closed", False):
        return
    try:
        await ws.send_str(encode_text_message(obj))
    except ConnectionResetError:
        pass


async def _send_binary(ws: Any, device_id: str, msg_type: int, payload: bytes) -> None:
    if getattr(ws, "closed", False):
        return
    seq = registry.next_seq(device_id)
    try:
        await ws.send_bytes(make_binary_frame(msg_type, seq, payload))
    except ConnectionResetError:
        pass


async def _send_audio_end(ws: Any, follow_up: bool, *, device_id: str | None = None) -> None:
    if not follow_up and device_id:
        from vauxr.humans.identifier import get_human_identifier

        get_human_identifier().reset_device(device_id)
    await _send_json(ws, {"type": "audio.end", "follow_up": follow_up})


def _record_completed_turn(device_id: str, user_text: str, assistant_text: str) -> None:
    from vauxr.realtime.session import get_manager

    get_manager().record_turn(device_id, user_text, assistant_text)


async def _synthesize_and_send(
    ws: Any,
    device_id: str,
    text: str,
    abort: asyncio.Event,
    target_rate: int | None,
    selection: Selection | None = None,
) -> None:
    if not text:
        return
    state = {"sent_start": False}

    def on_rate(rate: int) -> None:
        if not state["sent_start"]:
            asyncio.create_task(_send_json(ws, {"type": "audio.start", "sample_rate": rate}))
            state["sent_start"] = True

    woke = False

    async def on_waking(retry_after: float) -> None:
        nonlocal woke
        woke = True
        await _send_json(ws, waking_status_event(retry_after=retry_after))

    try:
        with bind_waking_context(on_waking, abort):
            async for chunk in synthesize(
                text, device_id=device_id, selection=selection, target_rate=target_rate, abort_event=abort, on_sample_rate=on_rate,
            ):
                if woke:
                    woke = False
                    await _send_json(ws, ready_status_event())
                if abort.is_set():
                    return
                await _send_binary(ws, device_id, 0x02, chunk)
    except Exception as e:  # noqa: BLE001
        if isinstance(e, VoiceEngineWakingError):
            log.warning("TTS voice engine waking timed out for %s", device_id)
            await _send_json(
                ws,
                {
                    "type": "error",
                    "code": "VOICE_ENGINE_WAKING_TIMEOUT",
                    "message": VOICE_ENGINE_WAKING_TIMEOUT_MESSAGE,
                },
            )
            return
        log.error("TTS error: %s", e)
        await _send_json(ws, {"type": "error", "code": "TTS_ERROR",
                              "message": "Selected speech provider unavailable"})


async def _synthesize_error_message(
    ws: Any, device_id: str, abort: asyncio.Event, target_rate: int | None,
    selection: Selection | None = None,
) -> None:
    state = {"sent_start": False}

    def on_rate(rate: int) -> None:
        if not state["sent_start"]:
            asyncio.create_task(_send_json(ws, {"type": "audio.start", "sample_rate": rate}))
            state["sent_start"] = True

    try:
        async for chunk in synthesize(
            _ERROR_FALLBACK_TEXT, device_id=device_id, selection=selection, target_rate=target_rate,
            abort_event=abort, on_sample_rate=on_rate
        ):
            if abort.is_set():
                return
            await _send_binary(ws, device_id, 0x02, chunk)
    except Exception as e:  # noqa: BLE001
        log.error("TTS error for error message: %s", e)


# --- Routing ---


async def _route_via_openclaw_direct(
    device_id: str,
    transcript_text: str,
    ws: Any,
    openclaw_client: OpenClawClient,
    abort: asyncio.Event,
    target_rate: int | None,
    *,
    selection: Selection | None = None,
    send_audio_end: Callable[[bool], Awaitable[None]] | None = None,
) -> None:
    selection = selection or resolve(device_id)
    if send_audio_end is None:
        async def send_audio_end(follow_up: bool) -> None:
            await _send_audio_end(ws, follow_up, device_id=device_id)

    session_key = f"vauxr:{device_id}"
    full_reply = ""

    def on_delta(text: str) -> None:
        nonlocal full_reply
        # openclaw-direct sends cumulative deltas — keep the latest as the
        # full reply (matches src/pipeline.ts routeViaOpenClawDirect).
        full_reply = text

    try:
        with _track_awaiting_response(device_id, abort):
            await openclaw_client.chat(session_key, transcript_text, on_delta)
    except Exception as err:  # noqa: BLE001
        await _send_json(
            ws, {"type": "error", "code": "BACKEND_ERROR", "message": str(err)}
        )
        await _synthesize_error_message(ws, device_id, abort, target_rate, selection)
        if not abort.is_set():
            await send_audio_end(False)
        return

    if abort.is_set():
        return

    result = resolve_follow_up(full_reply, _follow_up_mode_for(device_id))
    log.info(
        "LLM reply (%d chars, follow_up=%s): %s",
        len(result.reply_text),
        result.follow_up,
        result.reply_text[:200],
    )
    await _synthesize_and_send(ws, device_id, result.reply_text, abort, target_rate, selection)
    if not abort.is_set():
        _record_completed_turn(device_id, transcript_text, result.reply_text)
        if hasattr(ws, "turn_completed"):
            await ws.turn_completed(result.reply_text)
        await send_audio_end(result.follow_up)


async def _speak_passive_ws_result(
    device_id: str, socket: Any, text: str, selection: Selection,
    target_rate: int | None, owns_conversation: Current,
) -> Delivery:
    """A follow-up-enabled WS conversation can receive a fresh native audio span."""
    live = registry.get(device_id)
    if live is None or not owns_conversation() or live.state != "listening" or live.abort_event is not None:
        return "retired"
    output_abort = asyncio.Event()
    live.abort_event = output_abort
    registry.set_state(device_id, "speaking")

    def owns() -> bool:
        return (not output_abort.is_set() and owns_conversation() and registry.get(device_id) is live
                and live.abort_event is output_abort)

    sample_rate = 0
    chunks_sent = False

    def on_rate(rate: int) -> None:
        nonlocal sample_rate
        sample_rate = rate

    try:
        async with asyncio.timeout(_AGENT_RESPONSE_TIMEOUT_S):
            async for chunk in synthesize(
                text, device_id=device_id, selection=selection, target_rate=target_rate,
                abort_event=output_abort, on_sample_rate=on_rate,
            ):
                if not owns():
                    return "interrupted"
                if not chunks_sent:
                    if not sample_rate:
                        return "not_sent"
                    await _send_json(socket, {"type": "audio.start", "sample_rate": sample_rate})
                if not owns():
                    return "interrupted"
                await _send_binary(socket, device_id, 0x02, chunk)
                chunks_sent = True
            if not owns():
                return "interrupted"
            return "sent" if chunks_sent else "not_sent"
    except (OSError, RuntimeError, TimeoutError, ValueError):
        log.warning("Delegated WS speech could not be sent")
        return "not_sent"
    finally:
        try:
            if owns() and chunks_sent:
                await _send_audio_end(socket, True, device_id=device_id)
        finally:
            if registry.get(device_id) is live and live.abort_event is output_abort:
                live.abort_event = None
                if live.state == "speaking":
                    registry.set_state(device_id, "listening")


async def _route_via_agent(
    device_id: str,
    transcript_text: str,
    ws: Any,
    agent_server: AgentServer,
    abort: asyncio.Event,
    target_rate: int | None,
    *,
    selection: Selection | None = None,
    send_audio_end: Callable[[bool], Awaitable[None]] | None = None,
) -> None:
    selection = selection or resolve(device_id)
    if send_audio_end is None:
        async def send_audio_end(follow_up: bool) -> None:
            await _send_audio_end(ws, follow_up, device_id=device_id)

    log.info("Awaiting agent response for %s", device_id)
    idle_pause_ms = get_config().streaming_tts.idle_pause_ms
    start_state = {"sent_start": False}

    socket = getattr(ws, "ws", ws)  # The production turn output fences writes on the raw socket.
    entry = registry.get(device_id)
    revision = (entry.binding.prompt_revision, entry.binding.realtime_revision) if entry is not None else None
    turn_current = getattr(ws, "turn_current", None)
    sealed = False
    kept_open = False
    completed = False
    origin_ended = asyncio.Event()
    chunks_sent = 0
    continuation: tuple[str, bool, Current, asyncio.Future[Delivery]] | None = None

    def valid_origin() -> bool:
        live = registry.get(device_id)
        return (
            entry is not None and live is not None and live.ws is socket and live.binding is entry.binding
            and not live.ws.closed and live.state != "offline" and not abort.is_set()
            and (live.binding.prompt_revision, live.binding.realtime_revision) == revision
            and (turn_current is None or turn_current()) and not get_store().chat_only(device_id)
        )

    async def speak_result(text: str, follow_up: bool, is_current: Current) -> Delivery:
        nonlocal continuation
        if not valid_origin() or not is_current():
            return "retired"
        if sealed:
            await origin_ended.wait()
            if not completed or not valid_origin() or not is_current():
                return "retired"
            if not kept_open or turn_current is None:
                return "closed"
            # The WS handler releases its ack stream just after audio.end.
            try:
                async with asyncio.timeout(_AGENT_RESPONSE_TIMEOUT_S):
                    while valid_origin() and is_current():
                        live = registry.get(device_id)
                        if live is not None and live.abort_event is not abort:
                            return await _speak_passive_ws_result(
                                device_id, socket, text, selection, target_rate,
                                lambda: valid_origin() and is_current(),
                            )
                        await asyncio.sleep(0.05)
            except TimeoutError:
                return "not_sent"
            return "retired"
        if continuation is not None:
            return "not_sent"
        receipt: asyncio.Future[Delivery] = asyncio.get_running_loop().create_future()
        continuation = (text, follow_up, is_current, receipt)
        return await receipt

    origin = ReplyOrigin(
        speak_result, lambda: completed and (not kept_open or turn_current is None) and valid_origin(),
    )

    async def synth_segment(text: str) -> None:
        nonlocal chunks_sent
        if not text:
            return

        def on_rate(rate: int) -> None:
            if not start_state["sent_start"]:
                asyncio.create_task(_send_json(ws, {"type": "audio.start", "sample_rate": rate}))
                start_state["sent_start"] = True

        async for chunk in synthesize(
            text, device_id=device_id, selection=selection, target_rate=target_rate, abort_event=abort, on_sample_rate=on_rate,
        ):
            if abort.is_set():
                return
            await _send_binary(ws, device_id, 0x02, chunk)
            chunks_sent += 1

    def on_tts_error(error: Exception) -> None:
        log.error("TTS segment failed: %s", error)
        asyncio.create_task(_send_json(ws, {"type": "error", "code": "TTS_ERROR",
                                           "message": "Selected speech provider unavailable"}))

    queue = SegmentQueue(synthesize=synth_segment, abort_event=abort, on_error=on_tts_error)

    # accumulated stores the full reply for resolve_follow_up.
    accumulated = ""
    response_done: asyncio.Future[str] = asyncio.get_event_loop().create_future()

    def on_segment_flush(text: str) -> None:
        cleaned = strip_follow_up_tag_inline(text)
        if cleaned:
            queue.push(cleaned)

    def on_segment_end(final_segment: str | None) -> None:
        if final_segment is not None:
            cleaned = strip_follow_up_tag_inline(final_segment)
            if cleaned:
                queue.push(cleaned)
        queue.close()

    segmenter = IdleSegmenter(
        idle_pause_ms=idle_pause_ms, on_segment=on_segment_flush, on_end=on_segment_end
    )

    # Agent listener — these are called from the agent server's reader.
    def on_delta(_run_id: str, text: str) -> None:
        nonlocal accumulated
        if response_done.done():
            return
        accumulated += text
        segmenter.push(text)

    def on_end(_run_id: str) -> None:
        if response_done.done():
            return
        segmenter.end()
        response_done.set_result(accumulated)

    def on_error(_run_id: str, message: str) -> None:
        if response_done.done():
            return
        segmenter.abort()
        queue.close()
        response_done.set_exception(RuntimeError(message))

    listener = {"on_delta": on_delta, "on_end": on_end, "on_error": on_error}
    agent_server.add_response_listener(device_id, listener)

    # If abort fires, finish.
    abort_waiter = asyncio.create_task(abort.wait())

    def _on_abort(_t: asyncio.Task) -> None:
        if not response_done.done():
            segmenter.abort()
            queue.close()
            response_done.set_exception(RuntimeError("Aborted"))

    abort_waiter.add_done_callback(_on_abort)

    try:
        # Bind the exact response owner before dispatch, including local runtimes.
        with bind_reply_origin(origin if entry is not None and entry.ws is socket else None):
            sent = agent_server.send_transcript(device_id, transcript_text, listener=listener)
        if not sent:
            await _send_json(ws, {"type": "error", "code": "NO_AGENT", "message": "Active agent not connected"})
            if not abort.is_set():
                await send_audio_end(False)
            return
        try:
            with _track_awaiting_response(device_id, abort):
                full_reply = await asyncio.wait_for(response_done, timeout=_AGENT_RESPONSE_TIMEOUT_S)
        except TimeoutError:
            segmenter.abort()
            queue.close()
            await queue.done()
            abort_waiter.cancel()
            agent_server.remove_response_listener(device_id, listener)
            if abort.is_set():
                return
            await _send_json(
                ws,
                {
                    "type": "error",
                    "code": "BACKEND_ERROR",
                    "message": f"Agent response timeout after {int(_AGENT_RESPONSE_TIMEOUT_S)}s",
                },
            )
            await _synthesize_error_message(ws, device_id, abort, target_rate, selection)
            if not abort.is_set():
                await send_audio_end(False)
            return
        except RuntimeError as err:
            await queue.done()
            abort_waiter.cancel()
            agent_server.remove_response_listener(device_id, listener)
            if abort.is_set():
                return
            await _send_json(
                ws, {"type": "error", "code": "BACKEND_ERROR", "message": str(err)}
            )
            await _synthesize_error_message(ws, device_id, abort, target_rate, selection)
            if not abort.is_set():
                await send_audio_end(False)
            return

        abort_waiter.cancel()
        agent_server.remove_response_listener(device_id, listener)
        await queue.done()

        if abort.is_set():
            return

        result = resolve_follow_up(full_reply, _follow_up_mode_for(device_id))
        log.info(
            "Agent reply (%d chars, follow_up=%s): %s",
            len(result.reply_text),
            result.follow_up,
            result.reply_text[:200],
        )
        _record_completed_turn(device_id, transcript_text, result.reply_text)
        if hasattr(ws, "turn_completed"):
            await ws.turn_completed(result.reply_text)

        # The standard WS conversation ends with this audio.end. A result
        # admitted before that boundary can use the same 0x02 audio stream.
        follow_up = result.follow_up
        sealed = True
        if continuation is not None:
            text, keep_listening, is_current, receipt = continuation
            if valid_origin() and is_current() and not receipt.done():
                previous_chunks = chunks_sent
                try:
                    await synth_segment(text)
                except Exception as error:  # noqa: BLE001 - Match the primary Pipeline TTS queue.
                    on_tts_error(error)
                    if not receipt.done():
                        receipt.set_result("not_sent")
                else:
                    sent = chunks_sent > previous_chunks and valid_origin() and is_current()
                    if not receipt.done():
                        receipt.set_result("sent" if sent else "interrupted")
                    follow_up = follow_up or (sent and keep_listening)
        if not abort.is_set():
            await send_audio_end(follow_up)
            kept_open = follow_up
            completed = True
    finally:
        sealed = True
        origin_ended.set()
        if continuation is not None and not continuation[3].done():
            continuation[3].set_result("retired")
        abort_waiter.cancel()
        agent_server.remove_response_listener(device_id, listener)
        segmenter.abort()
        queue.close()
        await queue.done()


async def _identify_turn_human(device_id: str, audio_chunks: list[bytes]) -> dict[str, object] | None:
    from vauxr.humans import store as human_store
    from vauxr.humans.identifier import get_human_identifier, select_speech_pcm

    identifier = get_human_identifier()
    prior = identifier.get_state(device_id)
    if not human_store.has_enrolled_humans() and prior.human is None and not prior.active_humans:
        return None
    pcm = select_speech_pcm(audio_chunks)
    if not pcm:
        return None
    try:
        result = await asyncio.to_thread(identifier.identify_pcm, device_id, pcm)
        return result.control_event()
    except Exception as err:  # noqa: BLE001
        log.debug("Human identification skipped for %s: %s", device_id, err)
        return None


async def run_voice_turn(
    device_id: str,
    audio_chunks: list[bytes],
    ws: Any,
    openclaw_client: OpenClawClient | None,
    agent_server: AgentServer,
    abort: asyncio.Event,
    target_rate: int | None = None,
    *,
    selection: Selection | None = None,
    on_transcript: Callable[[str], None] | None = None,
) -> None:
    """Drive a full voice turn: parallel STT + human ID, route to active agent, TTS, audio.end."""

    if abort.is_set():
        return

    woke = False

    async def on_waking(retry_after: float) -> None:
        nonlocal woke
        woke = True
        await _send_json(ws, waking_status_event(retry_after=retry_after))

    try:
        selection = selection or resolve(device_id)
        with bind_waking_context(on_waking, abort):
            stt_task = asyncio.create_task(
                transcribe(audio_chunks, backend=selection.stt, device_id=device_id)
            )
        human_task = asyncio.create_task(_identify_turn_human(device_id, audio_chunks))
        transcript_text, human_event = await asyncio.gather(stt_task, human_task)
        if woke and not abort.is_set():
            await _send_json(ws, ready_status_event())
    except Exception as err:  # noqa: BLE001
        if isinstance(err, VoiceEngineWakingError):
            log.warning("STT voice engine waking timed out for %s", device_id)
            await _send_json(
                ws,
                {
                    "type": "error",
                    "code": "VOICE_ENGINE_WAKING_TIMEOUT",
                    "message": VOICE_ENGINE_WAKING_TIMEOUT_MESSAGE,
                },
            )
            return
        log.error("STT error for %s: %s", device_id, err)
        await _send_json(ws, {"type": "error", "code": "STT_ERROR", "message": str(err)})
        return

    if abort.is_set():
        return

    if not transcript_text or not transcript_text.strip():
        if is_awaiting_agent_response(device_id, agent_server):
            log.info("Ignoring empty transcript for %s while awaiting agent response", device_id)
            return
        if human_event is not None:
            await _send_json(ws, human_event)
        log.info("Empty transcript for %s — ending turn", device_id)
        await _send_audio_end(ws, False, device_id=device_id)
        return

    if on_transcript is not None:
        on_transcript(transcript_text)

    if abort.is_set():
        return

    if human_event is not None:
        await _send_json(ws, human_event)

    await run_text_turn(
        device_id, transcript_text, ws, openclaw_client, agent_server, abort, target_rate,
        selection=selection,
    )


async def run_text_turn(
    device_id: str,
    transcript_text: str,
    ws: Any,
    openclaw_client: OpenClawClient | None,
    agent_server: AgentServer,
    abort: asyncio.Event,
    target_rate: int | None = None,
    *,
    selection: Selection | None = None,
    send_audio_end: Callable[[bool], Awaitable[None]] | None = None,
) -> None:
    """Drive a turn from already-known user text (no STT). Used by voice turns
    after STT and by action-button prompt mappings.
    """
    selection = selection or resolve(device_id)
    if send_audio_end is None:
        async def send_audio_end(follow_up: bool) -> None:
            await _send_audio_end(ws, follow_up, device_id=device_id)

    if abort.is_set():
        return

    transcript_text = (transcript_text or "").strip()
    if not transcript_text:
        await send_audio_end(False)
        return

    log.info("Transcript for %s: %r", device_id, transcript_text)
    await _send_json(ws, {"type": "transcript", "text": transcript_text})

    if abort.is_set():
        return

    active = agent_server.get_active_agent(device_id)
    if active is not None and getattr(active, "type", None) == "openclaw-direct" and openclaw_client is not None:
        log.info("Routing via openclaw-direct for %s", device_id)
        await _route_via_openclaw_direct(
            device_id, transcript_text, ws, openclaw_client, abort, target_rate,
            selection=selection, send_audio_end=send_audio_end,
        )
    elif active is not None and getattr(active, "type", None) != "openclaw-direct":
        log.info("Routing via agent %r for %s", getattr(active, "name", "?"), device_id)
        agent_server.retain_media_turn(active.id, abort)
        try:
            await _route_via_agent(
                device_id, transcript_text, ws, agent_server, abort, target_rate,
                selection=selection, send_audio_end=send_audio_end,
            )
        finally:
            agent_server.release_media_turn(abort)
    else:
        log.warning("No active agent or backend available — dropping turn")
        await _send_json(
            ws, {"type": "error", "code": "NO_AGENT", "message": "No active agent configured"}
        )
        await send_audio_end(False)
