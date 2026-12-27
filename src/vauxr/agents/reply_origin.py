"""Bind a background result to the Pipeline transport that admitted its turn."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Literal

Delivery = Literal["sent", "output_drained", "closed", "retired", "not_sent", "interrupted"]
Current = Callable[[], bool]


@dataclass(frozen=True)
class ReplyOrigin:
    speak: Callable[[str, bool, Current], Awaitable[Delivery]]
    can_fallback: Current


_origin: ContextVar[ReplyOrigin | None] = ContextVar("vauxr_reply_origin", default=None)


def get_reply_origin() -> ReplyOrigin | None:
    return _origin.get()


@contextmanager
def bind_reply_origin(origin: ReplyOrigin | None) -> Iterator[None]:
    token = _origin.set(origin)
    try:
        yield
    finally:
        _origin.reset(token)
