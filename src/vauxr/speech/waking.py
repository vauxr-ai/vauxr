"""Shared helpers for OpenAI-compatible `gpu_waking` voice-engine startup state.

Detects transient GPU cold-start responses (HTTP 503 or WebSocket error event
with `code == "gpu_waking"`), normalizes bounded retry intervals, and emits
sanitized `voice.status` control messages without leaking credentials, audio,
or internal infrastructure identifiers.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

GPU_WAKING_CODE = "gpu_waking"
VOICE_ENGINE_WAKING_REASON = "voice_engine_waking"
VOICE_ENGINE_WAKING_MESSAGE = "Waking voice engine..."
VOICE_ENGINE_WAKING_TIMEOUT_MESSAGE = (
    "Voice engine did not finish waking in time. Please try again."
)

DEFAULT_GPU_WAKING_RETRY_AFTER_S = 5.0
MIN_GPU_WAKING_RETRY_AFTER_S = 1.0
MAX_GPU_WAKING_RETRY_AFTER_S = 30.0
MAX_GPU_WAKING_ATTEMPTS = 24
MAX_GPU_WAKING_WAIT_S = 120.0

WakingNotifier = Callable[[float], Awaitable[None] | None]

_waking_notifier: ContextVar[WakingNotifier | None] = ContextVar(
    "vauxr_waking_notifier",
    default=None,
)
_waking_abort: ContextVar[asyncio.Event | None] = ContextVar(
    "vauxr_waking_abort",
    default=None,
)


def parse_retry_after(
    header_value: str | None = None,
    payload_value: object = None,
    *,
    default: float = DEFAULT_GPU_WAKING_RETRY_AFTER_S,
) -> float:
    """Parse a Retry-After header or JSON retry_after value into bounded seconds."""
    candidate: float | None = None
    if isinstance(payload_value, (int, float)) and not isinstance(payload_value, bool):
        candidate = float(payload_value)
    elif isinstance(payload_value, str) and payload_value.strip():
        try:
            candidate = float(payload_value.strip())
        except ValueError:
            candidate = None
    if candidate is None and isinstance(header_value, str) and header_value.strip():
        try:
            candidate = float(header_value.strip())
        except ValueError:
            candidate = None
    if candidate is None or candidate <= 0:
        return default
    return max(MIN_GPU_WAKING_RETRY_AFTER_S, min(MAX_GPU_WAKING_RETRY_AFTER_S, candidate))


def is_gpu_waking_payload(payload: object) -> tuple[bool, object]:
    """Return (is_waking, raw_retry_after) for an OpenAI-compatible error payload."""
    if not isinstance(payload, dict):
        return False, None
    err = payload.get("error")
    if not isinstance(err, dict):
        return False, None
    if err.get("code") != GPU_WAKING_CODE:
        return False, None
    retry_after = err.get("retry_after")
    if retry_after is None:
        retry_after = payload.get("retry_after")
    return True, retry_after


def waking_status_event(*, retry_after: float | None = None) -> dict[str, object]:
    """Build a sanitized device-WS control message for the waking voice engine state."""
    event: dict[str, object] = {
        "type": "voice.status",
        "status": "waking",
        "reason": VOICE_ENGINE_WAKING_REASON,
        "message": VOICE_ENGINE_WAKING_MESSAGE,
    }
    if retry_after is not None:
        event["retry_after"] = round(float(retry_after), 2)
    return event


def ready_status_event() -> dict[str, object]:
    """Build a device-WS control message clearing the waking voice engine state."""
    return {
        "type": "voice.status",
        "status": "ready",
        "reason": VOICE_ENGINE_WAKING_REASON,
    }


def current_waking_notifier() -> WakingNotifier | None:
    return _waking_notifier.get()


def current_waking_abort() -> asyncio.Event | None:
    return _waking_abort.get()


@contextmanager
def bind_waking_context(
    notifier: WakingNotifier | None,
    abort: asyncio.Event | None = None,
) -> Iterator[None]:
    """Bind a per-turn waking status notifier and optional abort event."""
    tok_notifier = _waking_notifier.set(notifier)
    tok_abort = _waking_abort.set(abort)
    try:
        yield
    finally:
        _waking_abort.reset(tok_abort)
        _waking_notifier.reset(tok_notifier)


async def notify_waking(
    retry_after: float,
    notifier: WakingNotifier | None = None,
) -> None:
    """Invoke the explicit or context-bound waking notifier."""
    cb = notifier or _waking_notifier.get()
    if cb is None:
        return
    result = cb(retry_after)
    if result is not None:
        await result


async def sleep_or_abort(
    delay: float,
    abort: asyncio.Event | None = None,
) -> bool:
    """Sleep for `delay` seconds unless `abort` is set.

    Returns True if the wait completed normally, False if cancelled by `abort`.
    """
    if abort is None:
        await asyncio.sleep(delay)
        return True
    if abort.is_set():
        return False
    try:
        await asyncio.wait_for(abort.wait(), timeout=delay)
        return False
    except TimeoutError:
        return not abort.is_set()
