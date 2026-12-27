"""Media-independent backend conversation protocol and transcript ownership."""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Callable, Mapping
from typing import Literal, Protocol

log = logging.getLogger(__name__)


class Request(Protocol):
    async def __call__(
        self, operation: str, payload: Mapping[str, object] | None = None, *, timeout: float = 30,
    ) -> dict[str, object]: ...


class RealtimeTransport(Protocol):
    async def __call__(
        self, agent_id: str, device_id: str, session: str, operation: str,
        payload: Mapping[str, object] | None = None, *, timeout: float = 30,
    ) -> dict[str, object]: ...


async def bootstrap_conversation(request: Request) -> dict[str, object]:
    return await request("bootstrap")


async def consult_conversation(
    request: Request, utterance: str, *, timeout: float = 300,
) -> dict[str, object]:
    return await request("consult", {"request": utterance}, timeout=timeout)


async def release_conversation(request: Request) -> None:
    try:
        await asyncio.wait_for(request("release"), timeout=1.5)
    except Exception as error:  # noqa: BLE001 - Teardown is best effort.
        log.debug("Backend conversation release unavailable (%s)", type(error).__name__)


class ConversationBuffer:
    """Share immutable fragment batches between the audio and text turn owners."""

    request: Request

    def init_buffer(self) -> None:
        self.fragments: list[dict[str, object]] = []
        self.consultable_user_ids: list[str] = []
        self.flush_lock = asyncio.Lock()

    async def _record_batch(self, limit: int) -> None:
        batch = self.fragments[:limit]
        if self.consultable_user_ids and any(
            fragment["id"] == self.consultable_user_ids[0] for fragment in batch
        ):
            # A lost ACK leaves this batch retryable by ID, but not consultable.
            self.consultable_user_ids.clear()
        await self.request("record", {"fragments": batch})
        del self.fragments[: len(batch)]

    async def flush_transcript(self, *, include_consultable: bool = True) -> None:
        while True:
            async with self.flush_lock:
                if not self.fragments:
                    return
                limit = 64
                if not include_consultable and self.consultable_user_ids:
                    start_id = self.consultable_user_ids[0]
                    index = next(
                        (i for i, fragment in enumerate(self.fragments) if fragment["id"] == start_id),
                        None,
                    )
                    if index == 0:
                        return
                    if index is not None:
                        limit = min(index, 64)
                await self._record_batch(limit)


async def claim_utterance(
    buffer: ConversationBuffer, turn_id: str, is_current: Callable[[], bool],
) -> str | None:
    """Transfer the current utterance to dispatch only after earlier records commit."""
    async with buffer.flush_lock:
        while (
            buffer.consultable_user_ids
            and buffer.consultable_user_ids[-1] == turn_id
            and is_current()
        ):
            start_id = buffer.consultable_user_ids[0]
            index = next(
                (i for i, fragment in enumerate(buffer.fragments) if fragment["id"] == start_id),
                None,
            )
            if index is None:
                return None
            if index:
                # Earlier turns must be in history before dispatching this one.
                await buffer._record_batch(min(index, 64))
                continue
            # Dispatch owns every fragment even if its acknowledgment is lost.
            count = len(buffer.consultable_user_ids)
            claimed = buffer.fragments[:count]
            del buffer.fragments[:count]
            buffer.consultable_user_ids.clear()
            if count == 1:
                return str(claimed[0]["text"])
            return " ".join(str(fragment["text"]).strip() for fragment in claimed)
    return None


class BackendConversation(ConversationBuffer):
    def __init__(self, transport: RealtimeTransport, agent_id: str, device_id: str) -> None:
        self.transport = transport
        self.agent_id = agent_id
        self.device_id = device_id
        self.session_id = secrets.token_hex(16)
        self.sequence = 0
        self.init_buffer()

    async def request(
        self, operation: str, payload: Mapping[str, object] | None = None, *, timeout: float = 30,
    ) -> dict[str, object]:
        return await self.transport(
            self.agent_id, self.device_id, self.session_id, operation, payload, timeout=timeout,
        )

    def append(self, role: Literal["user", "assistant"], text: str, *, consultable: bool = False) -> str:
        self.sequence += 1
        turn_id = f"{self.session_id}-{self.sequence}"
        self.fragments.append({"id": turn_id, "role": role, "text": text, "delivered": False})
        if consultable:
            self.consultable_user_ids.append(turn_id)
        return turn_id


class BackendConversationTurn:
    """Order Pipeline records and consults without blocking the spoken reply."""

    def __init__(
        self, backend: BackendConversation, text: str, is_current: Callable[[], bool],
        previous: asyncio.Future[bool] | None, settled: asyncio.Future[bool],
    ) -> None:
        self.backend = backend
        self.text = text
        self.is_current = is_current
        self.previous = previous
        self.settled = settled
        self.reply: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self.delegated = False

    async def run(self, timeout: float = 300) -> dict[str, object]:
        saved = False
        opened = False
        try:
            reply = await self.reply
            if self.previous is not None and not await asyncio.shield(self.previous):
                raise RuntimeError("Earlier backend history could not be saved")
            if not self.delegated and not reply:
                saved = True
                return {}
            if not self.is_current():
                raise RuntimeError("Backend conversation route changed")
            opened = True
            await bootstrap_conversation(self.backend.request)
            utterance = self.backend.append("user", self.text, consultable=self.delegated)
            result: dict[str, object] = {}
            if self.delegated:
                prompt = await claim_utterance(self.backend, utterance, self.is_current)
                if prompt is None:
                    raise RuntimeError("Backend conversation route changed")
                try:
                    result = await consult_conversation(self.backend.request, prompt, timeout=timeout)
                finally:
                    # Dispatch owns the user's words even if the result is lost.
                    if reply:
                        self.backend.append("assistant", reply)
                        await self._flush()
            else:
                if reply:
                    self.backend.append("assistant", reply)
                await self._flush()
            saved = True
            return result
        finally:
            if opened:
                await release_conversation(self.backend.request)
            if not self.settled.done():
                self.settled.set_result(saved)

    async def _flush(self) -> None:
        try:
            await self.backend.flush_transcript()
        except (RuntimeError, TimeoutError, OSError):
            # Replay only records with stable fragment IDs, never a consultation.
            await self.backend.flush_transcript()
