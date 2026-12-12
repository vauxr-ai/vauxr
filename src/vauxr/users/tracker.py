"""3-zone confidence speaker identification and per-device multi-speaker sticky state.

3-zone confidence rules:
  - confidence >= 0.70 on >= 1.5s speech -> latch speaker
  - duration < 1.5s or 0.50 <= confidence < 0.70 -> hold active sticky speaker
    mid-conversation, or "unknown" on cold wake
  - confidence < 0.50 on >= 2.0s speech -> "unknown" (clears latched speaker)
"""

from __future__ import annotations

import logging
import math
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from vauxr.users import avatars
from vauxr.users import store as user_store
from vauxr.users.embedder import (
    TARGET_SAMPLE_RATE,
    SpeakerEmbedder,
    get_embedder,
    pcm16_duration_seconds,
)

log = logging.getLogger("vauxr.users.tracker")

LATCH_CONFIDENCE = 0.70
HOLD_CONFIDENCE = 0.50
MIN_LATCH_DURATION_S = 1.5
MIN_REJECT_DURATION_S = 2.0
MAX_TAP_DURATION_S = 3.0


@dataclass(frozen=True)
class IdentifiedSpeaker:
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
class ActiveSpeaker:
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
    current_speaker: IdentifiedSpeaker | None = None
    active_speakers: dict[str, ActiveSpeaker] = field(default_factory=dict)


@dataclass(frozen=True)
class IdentificationResult:
    speaker: IdentifiedSpeaker | None
    active_speakers: tuple[ActiveSpeaker, ...]

    def agent_payload(self) -> dict[str, object]:
        return {
            "speaker": self.speaker.agent_dict() if self.speaker is not None else "unknown",
            "active_speakers": [s.to_dict() for s in self.active_speakers],
        }

    def control_event(self) -> dict[str, object]:
        return {
            "type": "speaker.identified",
            "speaker": self.speaker.control_dict() if self.speaker is not None else "unknown",
            "active_speakers": [s.to_dict() for s in self.active_speakers],
        }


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


def _user_best_score(embedding: list[float], voiceprints: tuple[tuple[float, ...], ...]) -> float:
    if not voiceprints:
        return 0.0
    best = max(cosine_similarity(embedding, vp) for vp in voiceprints)
    if len(voiceprints) > 1:
        dim = len(voiceprints[0])
        if all(len(vp) == dim for vp in voiceprints):
            centroid = [sum(vp[i] for vp in voiceprints) / len(voiceprints) for i in range(dim)]
            best = max(best, cosine_similarity(embedding, centroid))
    return best


class SpeakerTracker:
    """In-memory per-device multi-speaker sticky state & 3-zone classifier."""

    def __init__(self, embedder: SpeakerEmbedder | None = None) -> None:
        self._embedder = embedder
        self._lock = threading.Lock()
        self._devices: dict[str, _DeviceConversationState] = {}

    def _get_embedder(self) -> SpeakerEmbedder:
        return self._embedder if self._embedder is not None else get_embedder()

    def _ordered_active(self, state: _DeviceConversationState) -> tuple[ActiveSpeaker, ...]:
        return tuple(
            sorted(state.active_speakers.values(), key=lambda s: s.last_heard_at, reverse=True)
        )

    def get_state(self, device_id: str) -> IdentificationResult:
        with self._lock:
            state = self._devices.get(device_id)
            if state is None:
                return IdentificationResult(speaker=None, active_speakers=())
            return IdentificationResult(
                speaker=state.current_speaker,
                active_speakers=self._ordered_active(state),
            )

    def reset_device(self, device_id: str) -> None:
        with self._lock:
            self._devices.pop(device_id, None)

    def remove_user(self, user_id: str) -> None:
        """Drop a deleted or cleared user from all active device states."""
        with self._lock:
            for state in self._devices.values():
                if state.current_speaker and state.current_speaker.id == user_id:
                    state.current_speaker = None
                state.active_speakers.pop(user_id, None)

    def identify_pcm(
        self,
        device_id: str,
        pcm16: bytes,
        sample_rate: int = TARGET_SAMPLE_RATE,
        *,
        cold_wake: bool = False,
    ) -> IdentificationResult:
        """Identify speaker from up to 3s of PCM16 speech and update sticky state."""
        enrolled = [u for u in user_store.get_all() if u.has_voiceprint]
        if not enrolled:
            if cold_wake:
                self.reset_device(device_id)
                return IdentificationResult(speaker=None, active_speakers=())
            return self.get_state(device_id)

        max_bytes = int(MAX_TAP_DURATION_S * sample_rate) * 2
        clipped = pcm16[:max_bytes] if len(pcm16) > max_bytes else pcm16
        duration_s = pcm16_duration_seconds(clipped, sample_rate)

        embedder = self._get_embedder()
        if not embedder.is_ready():
            if cold_wake:
                self.reset_device(device_id)
                return IdentificationResult(speaker=None, active_speakers=())
            return self.get_state(device_id)

        embedding = embedder.embed_pcm16(clipped, sample_rate=sample_rate) if duration_s >= MIN_LATCH_DURATION_S else None

        best_user: user_store.User | None = None
        best_score = -1.0
        if embedding is not None:
            for user in enrolled:
                score = _user_best_score(embedding, user.voiceprints)
                if score > best_score:
                    best_score = score
                    best_user = user

        return self.apply_observation(
            device_id,
            matched_user=best_user,
            confidence=best_score if best_user is not None else 0.0,
            duration_s=duration_s,
            cold_wake=cold_wake,
        )

    def apply_observation(
        self,
        device_id: str,
        *,
        matched_user: user_store.User | None,
        confidence: float,
        duration_s: float,
        cold_wake: bool = False,
    ) -> IdentificationResult:
        """Apply the 3-zone confidence decision and update per-device sticky state."""
        now_iso = datetime.now(tz=UTC).isoformat().replace("+00:00", "Z")
        with self._lock:
            if cold_wake:
                state = _DeviceConversationState()
                self._devices[device_id] = state
            else:
                state = self._devices.setdefault(device_id, _DeviceConversationState())

            # Zone 1: High confidence on sufficient speech -> latch speaker
            if matched_user is not None and duration_s >= MIN_LATCH_DURATION_S and confidence >= LATCH_CONFIDENCE:
                meta = avatars.metadata(matched_user.id)
                avatar_url = meta.get("avatar_url")
                avatar_rev = meta.get("avatar_revision")
                identified = IdentifiedSpeaker(
                    id=matched_user.id,
                    name=matched_user.name,
                    confidence=confidence,
                    sticky=False,
                    avatar_url=avatar_url,
                    avatar_revision=avatar_rev,
                )
                state.current_speaker = identified
                state.active_speakers[matched_user.id] = ActiveSpeaker(
                    id=matched_user.id,
                    name=matched_user.name,
                    avatar_url=avatar_url,
                    last_heard_at=now_iso,
                    confidence=confidence,
                )
                return IdentificationResult(
                    speaker=identified,
                    active_speakers=self._ordered_active(state),
                )

            # Zone 3: Low confidence on >= 2.0s speech -> unknown
            if duration_s >= MIN_REJECT_DURATION_S and confidence < HOLD_CONFIDENCE:
                state.current_speaker = None
                return IdentificationResult(
                    speaker=None,
                    active_speakers=self._ordered_active(state),
                )

            # Zone 2: Short clip (< 1.5s), medium confidence (0.50-0.70), or
            # low confidence on < 2.0s -> hold active sticky speaker mid-conversation,
            # or unknown on cold wake.
            if not cold_wake and state.current_speaker is not None:
                prev = state.current_speaker
                # Refresh name/avatar in case user was renamed/updated mid-session
                fresh = user_store.get_by_id(prev.id)
                if fresh is not None:
                    meta = avatars.metadata(fresh.id)
                    held = IdentifiedSpeaker(
                        id=fresh.id,
                        name=fresh.name,
                        confidence=prev.confidence,
                        sticky=True,
                        avatar_url=meta.get("avatar_url"),
                        avatar_revision=meta.get("avatar_revision"),
                    )
                    state.current_speaker = held
                    return IdentificationResult(
                        speaker=held,
                        active_speakers=self._ordered_active(state),
                    )
                state.current_speaker = None

            return IdentificationResult(
                speaker=None,
                active_speakers=self._ordered_active(state),
            )


_tracker: SpeakerTracker | None = None


def get_tracker() -> SpeakerTracker:
    global _tracker
    if _tracker is None:
        _tracker = SpeakerTracker()
    return _tracker


def reset_tracker() -> None:
    global _tracker
    _tracker = None


def select_speech_pcm(audio_chunks: list[bytes], sample_rate: int = TARGET_SAMPLE_RATE) -> bytes:
    """Concatenate up to MAX_TAP_DURATION_S of PCM16 chunks for speaker embedding."""
    max_bytes = int(MAX_TAP_DURATION_S * sample_rate) * 2
    buf = bytearray()
    for chunk in audio_chunks:
        if not chunk:
            continue
        remaining = max_bytes - len(buf)
        if remaining <= 0:
            break
        buf.extend(chunk[:remaining])
    return bytes(buf)
