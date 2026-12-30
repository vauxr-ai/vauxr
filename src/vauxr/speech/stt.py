"""Provider-agnostic core STT dispatcher.

Routes transcription requests through PluginHost / STTAdapter implementations
without coupling core speech to any specific wire protocol.
"""

from __future__ import annotations

from collections.abc import Sequence

from vauxr.speech.store import Backend, resolve


async def transcribe(
    chunks: Sequence[bytes],
    sample_rate: int = 16000,
    timeout: float = 30.0,
    *,
    backend: Backend | None = None,
    device_id: str | None = None,
) -> str:
    """Send audio chunks to the selected STT plugin adapter, return the first transcript text."""
    from vauxr.speech.catalog import resolve_adapter

    backend = backend or resolve().stt
    resolved = resolve_adapter("stt", backend.adapter)
    if resolved is None:
        raise RuntimeError(f"STT plugin for adapter {backend.adapter!r} is disabled or unavailable")
    adapter = resolved[1]
    backend_fn = getattr(adapter, "transcribe_backend", None)
    if callable(backend_fn):
        return await backend_fn(
            chunks, sample_rate=sample_rate, timeout=timeout, backend=backend, device_id=device_id,
        )
    text = await adapter.transcribe(
        chunks, sample_rate=sample_rate, timeout=timeout, device_id=device_id,
    )
    if text.strip():
        from vauxr.devices.metrics import record

        record(device_id, "stt_transcriptions")
    return text
