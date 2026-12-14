"""3-zone confidence human identification and per-device sticky state.

3-zone confidence rules (calibrated for WeSpeaker ResNet34-LM over WebRTC Opus):
  - confidence >= 0.45 on >= 1.0s speech (and runner-up margin >= 0.10 when 2+ humans
    are enrolled) -> latch human
  - duration < 1.0s, 0.35 <= confidence < 0.45, or ambiguous runner-up margin ->
    hold active sticky human mid-conversation, or "unknown" on cold wake
  - confidence < 0.35 on >= 2.0s speech -> "unknown" (clears latched human)
  - sticky state expires after 180s (3 minutes) since last heard, or immediately on
    Standby / disconnect.
"""

from __future__ import annotations

import logging
import math
import struct
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from vauxr.humans import avatars
from vauxr.humans import store as human_store
from vauxr.humans.embedder import (
    TARGET_SAMPLE_RATE,
    HumanEmbedder,
    get_embedder,
    pcm16_duration_seconds,
)

log = logging.getLogger("vauxr.humans.identifier")

LATCH_CONFIDENCE = 0.45
HOLD_CONFIDENCE = 0.35
MIN_RUNNER_UP_MARGIN = 0.10
MIN_LATCH_DURATION_S = 1.0
MIN_REJECT_DURATION_S = 2.0
MAX_TAP_DURATION_S = 6.0
STICKY_WINDOW_S = 180.0

_LEADING_SILENCE_RMS = 200.0


@dataclass(frozen=True)
class IdentifiedHuman:
    id: str
    name: str
    confidence: float
    sticky: bool
    avatar_url: str | None = None
    avatar_revision: str | None = None

    def agent_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "confidence": round(self.confidence, 4),
            "sticky": self.sticky,
        }

    def control_dict(self) -> dict[str, object]:
        out: dict[str, object] = {
            "id": self.id,
            "name": self.name,
            "confidence": round(self.confidence, 4),
            "sticky": self.sticky,
        }
        if self.avatar_url:
            out["avatar_url"] = self.avatar_url
        if self.avatar_revision:
            out["avatar_revision"] = self.avatar_revision
        return out


@dataclass(frozen=True)
class ActiveHuman:
    id: str
    name: str
    last_heard_at: str
    confidence: float
    avatar_url: str | None = None

    def to_dict(self) -> dict[str, object]:
        out: dict[str, object] = {
            "id": self.id,
            "name": self.name,
            "last_heard_at": self.last_heard_at,
            "confidence": round(self.confidence, 4),
        }
        if self.avatar_url:
            out["avatar_url"] = self.avatar_url
        return out


@dataclass
class _DeviceConversationState:
    current_human: IdentifiedHuman | None = None
    current_heard_at: float = 0.0
    active_humans: dict[str, ActiveHuman] = field(default_factory=dict)
    active_heard_at: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class IdentificationResult:
    human: IdentifiedHuman | None
    active_humans: tuple[ActiveHuman, ...]

    def agent_payload(self) -> dict[str, object]:
        return {
            "human": self.human.agent_dict() if self.human is not None else "unknown",
            "active_humans": [h.to_dict() for h in self.active_humans],
        }

    def control_event(self) -> dict[str, object]:
        return {
            "type": "human.identified",
            "human": self.human.control_dict() if self.human is not None else "unknown",
            "active_humans": [h.to_dict() for h in self.active_humans],
        }


def cleared_control_event() -> dict[str, object]:
    """Control event clearing any displayed human on the device/browser."""
    return {"type": "human.identified", "human": "unknown", "active_humans": []}


def cosine_similarity(a: tuple[float, ...] | list[float], b: tuple[float, ...] | list[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for x, y in zip(a, b, strict=True):
        dot += x * y
        norm_a += x * x
        norm_b += y * y
    if norm_a <= 0.0 or norm_b <= 0.0:
        return 0.0
    return max(-1.0, min(1.0, dot / math.sqrt(norm_a * norm_b)))


def _human_best_score(embedding: list[float], voiceprints: tuple[tuple[float, ...], ...]) -> float:
    if not voiceprints:
        return 0.0
    best = max(cosine_similarity(embedding, vp) for vp in voiceprints)
    if len(voiceprints) > 1:
        dim = len(voiceprints[0])
        if all(len(vp) == dim for vp in voiceprints):
            centroid = [sum(vp[i] for vp in voiceprints) / len(voiceprints) for i in range(dim)]
            best = max(best, cosine_similarity(embedding, centroid))
    return best


class HumanIdentifier:
    """In-memory per-device multi-human sticky state & 3-zone classifier."""

    def __init__(
        self,
        embedder: HumanEmbedder | None = None,
        *,
        clock: Callable[[], float] | None = None,
        sticky_window_s: float = STICKY_WINDOW_S,
    ) -> None:
        self._embedder = embedder
        self._clock = clock if clock is not None else time.monotonic
        self._sticky_window_s = sticky_window_s
        self._lock = threading.Lock()
        self._devices: dict[str, _DeviceConversationState] = {}

    def _get_embedder(self) -> HumanEmbedder:
        return self._embedder if self._embedder is not None else get_embedder()

    def _prune_expired(self, state: _DeviceConversationState, now: float) -> None:
        if state.current_human is not None and (now - state.current_heard_at) >= self._sticky_window_s:
            state.current_human = None
            state.current_heard_at = 0.0
        expired = [
            hid for hid, heard_at in state.active_heard_at.items()
            if (now - heard_at) >= self._sticky_window_s
        ]
        for hid in expired:
            state.active_heard_at.pop(hid, None)
            state.active_humans.pop(hid, None)

    def _ordered_active(self, state: _DeviceConversationState) -> tuple[ActiveHuman, ...]:
        return tuple(
            sorted(state.active_humans.values(), key=lambda h: h.last_heard_at, reverse=True)
        )

    def get_state(self, device_id: str) -> IdentificationResult:
        now = self._clock()
        with self._lock:
            state = self._devices.get(device_id)
            if state is None:
                return IdentificationResult(human=None, active_humans=())
            self._prune_expired(state, now)
            return IdentificationResult(
                human=state.current_human,
                active_humans=self._ordered_active(state),
            )

    def reset_device(self, device_id: str) -> bool:
        """Clear device human state. Returns True only if a latched or active human was cleared."""
        with self._lock:
            state = self._devices.pop(device_id, None)
            if state is None:
                return False
            return state.current_human is not None or bool(state.active_humans)

    def remove_human(self, human_id: str) -> None:
        """Drop a deleted or cleared human from all active device states."""
        with self._lock:
            for state in self._devices.values():
                if state.current_human and state.current_human.id == human_id:
                    state.current_human = None
                    state.current_heard_at = 0.0
                state.active_humans.pop(human_id, None)
                state.active_heard_at.pop(human_id, None)

    def identify_pcm(
        self,
        device_id: str,
        pcm16: bytes,
        sample_rate: int = TARGET_SAMPLE_RATE,
        *,
        cold_wake: bool = False,
    ) -> IdentificationResult:
        """Identify human from up to MAX_TAP_DURATION_S (6s) of contiguous PCM16 speech and update sticky state."""
        enrolled = [h for h in human_store.get_all() if h.has_voiceprint]
        if not enrolled:
            log.info(
                "human_id: device=%s dur=%.2fs best=none score=0.000 runner_up=none zone=no_enrolled",
                device_id,
                pcm16_duration_seconds(pcm16, sample_rate),
            )
            if cold_wake:
                self.reset_device(device_id)
                return IdentificationResult(human=None, active_humans=())
            return self.get_state(device_id)

        max_bytes = int(MAX_TAP_DURATION_S * sample_rate) * 2
        clipped = pcm16[:max_bytes] if len(pcm16) > max_bytes else pcm16
        duration_s = pcm16_duration_seconds(clipped, sample_rate)

        embedder = self._get_embedder()
        if not embedder.is_ready():
            log.info(
                "human_id: device=%s dur=%.2fs best=none score=0.000 runner_up=none zone=model_not_ready",
                device_id,
                duration_s,
            )
            if cold_wake:
                self.reset_device(device_id)
                return IdentificationResult(human=None, active_humans=())
            return self.get_state(device_id)

        embedding = (
            embedder.embed_pcm16(clipped, sample_rate=sample_rate)
            if duration_s >= MIN_LATCH_DURATION_S
            else None
        )

        scored: list[tuple[float, human_store.Human]] = []
        if embedding is not None:
            for human in enrolled:
                scored.append((_human_best_score(embedding, human.voiceprints), human))
            scored.sort(key=lambda item: item[0], reverse=True)

        best_human = scored[0][1] if scored else None
        best_score = scored[0][0] if scored else 0.0
        runner_up_human = scored[1][1] if len(scored) > 1 else None
        runner_up_score = scored[1][0] if len(scored) > 1 else None

        return self.apply_observation(
            device_id,
            matched_human=best_human,
            confidence=best_score,
            duration_s=duration_s,
            cold_wake=cold_wake,
            runner_up_confidence=runner_up_score,
            runner_up_name=runner_up_human.name if runner_up_human is not None else None,
        )

    def apply_observation(
        self,
        device_id: str,
        *,
        matched_human: human_store.Human | None,
        confidence: float,
        duration_s: float,
        cold_wake: bool = False,
        runner_up_confidence: float | None = None,
        runner_up_name: str | None = None,
    ) -> IdentificationResult:
        """Apply the 3-zone confidence decision and update per-device sticky state."""
        now_iso = datetime.now(tz=UTC).isoformat().replace("+00:00", "Z")
        best_label = matched_human.name if matched_human is not None else "none"
        runner_label = (
            f"{runner_up_name}:{runner_up_confidence:.3f}"
            if runner_up_confidence is not None and runner_up_name
            else (f"{runner_up_confidence:.3f}" if runner_up_confidence is not None else "none")
        )
        margin_ok = (
            runner_up_confidence is None
            or (confidence - runner_up_confidence) >= MIN_RUNNER_UP_MARGIN
        )

        now_mono = self._clock()
        with self._lock:
            if cold_wake:
                state = _DeviceConversationState()
                self._devices[device_id] = state
            else:
                state = self._devices.setdefault(device_id, _DeviceConversationState())
                self._prune_expired(state, now_mono)

            # Zone 1: Sufficient speech + high confidence + runner-up margin -> latch human
            if (
                matched_human is not None
                and duration_s >= MIN_LATCH_DURATION_S
                and confidence >= LATCH_CONFIDENCE
                and margin_ok
            ):
                meta = avatars.metadata(matched_human.id)
                avatar_url = meta.get("avatar_url")
                avatar_rev = meta.get("avatar_revision")
                identified = IdentifiedHuman(
                    id=matched_human.id,
                    name=matched_human.name,
                    confidence=confidence,
                    sticky=False,
                    avatar_url=avatar_url,
                    avatar_revision=avatar_rev,
                )
                state.current_human = identified
                state.current_heard_at = now_mono
                state.active_humans[matched_human.id] = ActiveHuman(
                    id=matched_human.id,
                    name=matched_human.name,
                    avatar_url=avatar_url,
                    last_heard_at=now_iso,
                    confidence=confidence,
                )
                state.active_heard_at[matched_human.id] = now_mono
                log.info(
                    "human_id: device=%s dur=%.2fs best=%s score=%.3f runner_up=%s zone=latch",
                    device_id,
                    duration_s,
                    best_label,
                    confidence,
                    runner_label,
                )
                return IdentificationResult(
                    human=identified,
                    active_humans=self._ordered_active(state),
                )

            # Zone 3: Low confidence on >= 2.0s speech -> unknown
            if duration_s >= MIN_REJECT_DURATION_S and confidence < HOLD_CONFIDENCE:
                state.current_human = None
                state.current_heard_at = 0.0
                log.info(
                    "human_id: device=%s dur=%.2fs best=%s score=%.3f runner_up=%s zone=reject_unknown",
                    device_id,
                    duration_s,
                    best_label,
                    confidence,
                    runner_label,
                )
                return IdentificationResult(
                    human=None,
                    active_humans=self._ordered_active(state),
                )

            # Zone 2: Short clip (< 1.0s), medium confidence (0.35-0.45), ambiguous
            # runner-up margin, or low confidence on < 2.0s -> hold active sticky
            # human mid-conversation, or unknown on cold wake.
            if not cold_wake and state.current_human is not None:
                prev = state.current_human
                fresh = human_store.get_by_id(prev.id)
                if fresh is not None:
                    meta = avatars.metadata(fresh.id)
                    held = IdentifiedHuman(
                        id=fresh.id,
                        name=fresh.name,
                        confidence=prev.confidence,
                        sticky=True,
                        avatar_url=meta.get("avatar_url"),
                        avatar_revision=meta.get("avatar_revision"),
                    )
                    state.current_human = held
                    log.info(
                        "human_id: device=%s dur=%.2fs best=%s score=%.3f runner_up=%s zone=hold_sticky(%s)",
                        device_id,
                        duration_s,
                        best_label,
                        confidence,
                        runner_label,
                        held.name,
                    )
                    return IdentificationResult(
                        human=held,
                        active_humans=self._ordered_active(state),
                    )
                state.current_human = None
                state.current_heard_at = 0.0

            log.info(
                "human_id: device=%s dur=%.2fs best=%s score=%.3f runner_up=%s zone=hold_unknown",
                device_id,
                duration_s,
                best_label,
                confidence,
                runner_label,
            )
            return IdentificationResult(
                human=None,
                active_humans=self._ordered_active(state),
            )


_identifier: HumanIdentifier | None = None


def get_human_identifier() -> HumanIdentifier:
    global _identifier
    if _identifier is None:
        _identifier = HumanIdentifier()
    return _identifier


def reset_human_identifier() -> None:
    global _identifier
    _identifier = None


def _pcm16_rms(pcm: bytes) -> float:
    n = len(pcm) // 2
    if n == 0:
        return 0.0
    step = 4
    count = 0
    acc = 0.0
    for idx in range(0, n * 2, 2 * step):
        val = struct.unpack_from("<h", pcm, idx)[0]
        acc += val * val
        count += 1
    return math.sqrt(acc / max(1, count))


def select_speech_pcm(audio_chunks: list[bytes], sample_rate: int = TARGET_SAMPLE_RATE) -> bytes:
    """Trim leading silence only, then keep up to MAX_TAP_DURATION_S of contiguous PCM16 speech."""
    raw = b"".join(chunk for chunk in audio_chunks if chunk)
    if not raw:
        return b""
    max_bytes = int(MAX_TAP_DURATION_S * sample_rate) * 2
    start = 0
    frame_bytes = max(2, int(0.02 * sample_rate) * 2)
    while start + frame_bytes <= len(raw):
        if _pcm16_rms(raw[start : start + frame_bytes]) >= _LEADING_SILENCE_RMS:
            break
        start += frame_bytes
    if start >= len(raw):
        return raw[:max_bytes]
    return raw[start : start + max_bytes]
