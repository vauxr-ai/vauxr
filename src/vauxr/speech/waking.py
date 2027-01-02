"""Provider-agnostic core contract for voice-engine waking status and context propagation."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

VOICE_ENGINE_WAKING_REASON = "voice_engine_waking"
VOICE_ENGINE_WAKING_MESSAGE = "Waking voice engine..."
VOICE_ENGINE_WAKING_TIMEOUT_MESSAGE = (
    "Voice engine did not finish waking in time. Please try again."
)

WakingNotifier = Callable[[float], Awaitable[None] | None]


class VoiceEngineWakingError(Exception):
    """Raised by speech providers when a waking voice engine exceeds retry limits."""

    def __init__(
        self,
        message: str = VOICE_ENGINE_WAKING_TIMEOUT_MESSAGE,
        *,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.retry_after = retry_after
        self.reason = VOICE_ENGINE_WAKING_REASON


_waking_notifier: ContextVar[WakingNotifier | None] = ContextVar(
    "vauxr_waking_notifier",
    default=None,
)
_waking_abort: ContextVar[asyncio.Event | None] = ContextVar(
    "vauxr_waking_abort",
    default=None,
)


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
        return True
