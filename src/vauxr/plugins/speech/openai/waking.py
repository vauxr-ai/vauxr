"""OpenAI/Hush-specific `gpu_waking` wire-format helpers and retry constants."""

from __future__ import annotations

GPU_WAKING_CODE = "gpu_waking"

DEFAULT_GPU_WAKING_RETRY_AFTER_S = 5.0
MIN_GPU_WAKING_RETRY_AFTER_S = 1.0
MAX_GPU_WAKING_RETRY_AFTER_S = 30.0
MAX_GPU_WAKING_ATTEMPTS = 48
MAX_GPU_WAKING_WAIT_S = 240.0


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
