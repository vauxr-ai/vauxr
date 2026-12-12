"""Unit tests for in-process Speaker ID, 3-zone confidence, sticky state, and /api/users."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import math
import struct
import wave
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from vauxr.agents.server import AgentServer
from vauxr.web.owner import OWNER, cookie_name
from vauxr.config import EnvVars, reset_config
from vauxr.pipeline import run_voice_turn
from vauxr.users import avatars as user_avatars
from vauxr.users import embedder as user_embedder
from vauxr.users import store as user_store
from vauxr.users.tracker import SpeakerTracker, get_tracker, reset_tracker
from vauxr.web.server import make_http_app


def _make_sine_pcm16(duration_s: float, freq_hz: float = 440.0, sample_rate: int = 16000) -> bytes:
    n = int(round(duration_s * sample_rate))
    samples = [int(12000 * math.sin(2 * math.pi * freq_hz * i / sample_rate)) for i in range(n)]
    return struct.pack(f"<{n}h", *samples)


def _make_wav(duration_s: float, freq_hz: float = 440.0, sample_rate: int = 16000, channels: int = 1) -> bytes:
    pcm = _make_sine_pcm16(duration_s, freq_hz=freq_hz, sample_rate=sample_rate)
    if channels == 2:
        n = len(pcm) // 2
        vals = struct.unpack(f"<{n}h", pcm)
        interleaved = [v for s in vals for v in (s, s)]
        pcm = struct.pack(f"<{len(interleaved)}h", *interleaved)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


class _FakeEmbedder:
    """Deterministic embedder mapping audio energy/length or explicit override to unit vectors."""

    def __init__(self, vector: list[float] | None = None, *, ready: bool = True) -> None:
        self.vector = vector or [1.0, 0.0, 0.0, 0.0]
        self.ready = ready
        self.calls: list[tuple[int, int]] = []

    def is_ready(self) -> bool:
        return self.ready

    def embed_pcm16(
        self,
        pcm16: bytes,
        sample_rate: int = 16000,
        *,
        allow_download: bool = False,
    ) -> list[float] | None:
        self.calls.append((len(pcm16), sample_rate))
        if not self.ready:
            return None
        norm = math.sqrt(sum(x * x for x in self.vector))
        return [x / norm for x in self.vector]


@pytest.fixture(autouse=True)
def _isolated_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data_dir = tmp_path / "data"
    config_dir = tmp_path / "config"
    data_dir.mkdir()
    config_dir.mkdir()
    monkeypatch.setenv(EnvVars.VAUXR_DATA_DIR, str(data_dir))
    monkeypatch.setenv(EnvVars.VAUXR_CONFIG_DIR, str(config_dir))
    monkeypatch.setenv("VAUXR_SPEAKER_AUTO_DOWNLOAD", "0")
    reset_config()
    user_store.reset_for_tests()
    reset_tracker()
    user_embedder.set_embedder(None)
    yield data_dir
    user_embedder.set_embedder(None)
    reset_tracker()
    user_store.reset_for_tests()
    reset_config()


def test_user_store_crud_and_voiceprint_normalization(tmp_path: Path) -> None:
    created = user_store.create("Alice")
    assert created.id.startswith("usr_")
    assert created.name == "Alice"
    assert not created.has_voiceprint
    assert created.sample_count == 0

    renamed = user_store.rename(created.id, "Alice M.")
    assert renamed is not None
    assert renamed.name == "Alice M."

    # Multi-sample voiceprints are L2-normalized on persistence
    updated = user_store.set_voiceprints(created.id, [[3.0, 4.0, 0.0], [0.0, 5.0, 0.0]], replace=True)
    assert updated is not None
    assert updated.has_voiceprint
    assert updated.sample_count == 2
    assert math.isclose(updated.voiceprints[0][0], 0.6, rel_tol=1e-5)
    assert math.isclose(updated.voiceprints[0][1], 0.8, rel_tol=1e-5)

    # Reload from disk preserves data
    user_store.reset_for_tests()
    reloaded = user_store.get_by_id(created.id)
    assert reloaded is not None
    assert reloaded.name == "Alice M."
    assert reloaded.sample_count == 2

    cleared = user_store.clear_voiceprints(created.id)
    assert cleared is not None
    assert not cleared.has_voiceprint

    assert user_store.remove(created.id) is True
    assert user_store.get_by_id(created.id) is None


def test_embedder_decode_fbank_and_graceful_fallback(tmp_path: Path) -> None:
    wav_stereo_48k = _make_wav(1.0, freq_hz=300.0, sample_rate=48000, channels=2)
    pcm, sr = user_embedder.decode_audio_to_pcm16(wav_stereo_48k)
    assert sr == 16000
    assert abs(user_embedder.pcm16_duration_seconds(pcm, sr) - 1.0) < 0.05

    feats = user_embedder.extract_fbank(pcm, sample_rate=16000)
    assert feats.ndim == 2
    assert feats.shape[1] == 80
    assert feats.shape[0] > 50

    # Without model weights on disk and auto-download disabled, embedder degrades gracefully
    embedder = user_embedder.OnnxSpeakerEmbedder(weights_path=tmp_path / "missing.onnx")
    assert embedder.is_ready() is False
    assert embedder.embed_pcm16(pcm, sample_rate=16000) is None


def test_three_zone_confidence_and_multi_speaker_sticky_state(caplog: pytest.LogCaptureFixture) -> None:
    import logging

    alice = user_store.create("Alice")
    bob = user_store.create("Bob")
    user_store.set_voiceprints(alice.id, [[1.0, 0.0, 0.0, 0.0]])
    user_store.set_voiceprints(bob.id, [[0.0, 1.0, 0.0, 0.0]])

    tracker = SpeakerTracker()
    dev = "dev-living-room"

    with caplog.at_level(logging.INFO, logger="vauxr.users.tracker"):
        # Cold wake with short speech (< 1.0s) -> unknown
        res = tracker.apply_observation(dev, matched_user=alice, confidence=0.85, duration_s=0.7, cold_wake=True)
        assert res.speaker is None
        assert res.agent_payload()["speaker"] == "unknown"

        # Cold wake with medium confidence (0.35-0.52) -> unknown
        res = tracker.apply_observation(dev, matched_user=alice, confidence=0.45, duration_s=2.0, cold_wake=True)
        assert res.speaker is None

        # Cold wake with ambiguous runner-up margin (< 0.08) -> unknown
        res = tracker.apply_observation(
            dev,
            matched_user=alice,
            confidence=0.60,
            duration_s=1.2,
            cold_wake=True,
            runner_up_confidence=0.55,
            runner_up_name="Bob",
        )
        assert res.speaker is None

        # Zone 1: >= 0.52 on >= 1.0s with >= 0.08 margin -> latch Alice
        res = tracker.apply_observation(
            dev,
            matched_user=alice,
            confidence=0.62,
            duration_s=1.1,
            cold_wake=True,
            runner_up_confidence=0.30,
            runner_up_name="Bob",
        )
        assert res.speaker is not None
        assert res.speaker.id == alice.id
        assert res.speaker.sticky is False
        assert len(res.active_speakers) == 1
        assert res.active_speakers[0].id == alice.id

        # Zone 2a: Short speech (< 1.0s) mid-conversation -> hold sticky Alice
        res = tracker.apply_observation(dev, matched_user=None, confidence=0.10, duration_s=0.6, cold_wake=False)
        assert res.speaker is not None
        assert res.speaker.id == alice.id
        assert res.speaker.sticky is True

        # Zone 2b: Medium confidence (0.35-0.52) mid-conversation -> hold sticky Alice
        res = tracker.apply_observation(dev, matched_user=bob, confidence=0.44, duration_s=2.2, cold_wake=False)
        assert res.speaker is not None
        assert res.speaker.id == alice.id
        assert res.speaker.sticky is True

        # Zone 2c: Ambiguous runner-up margin mid-conversation -> hold sticky Alice
        res = tracker.apply_observation(
            dev,
            matched_user=bob,
            confidence=0.58,
            duration_s=1.5,
            cold_wake=False,
            runner_up_confidence=0.54,
            runner_up_name="Alice",
        )
        assert res.speaker is not None
        assert res.speaker.id == alice.id
        assert res.speaker.sticky is True

        # Multi-speaker: Bob speaks with >= 0.52 on >= 1.0s and clear margin -> latches Bob
        res = tracker.apply_observation(
            dev,
            matched_user=bob,
            confidence=0.72,
            duration_s=1.2,
            cold_wake=False,
            runner_up_confidence=0.30,
            runner_up_name="Alice",
        )
        assert res.speaker is not None
        assert res.speaker.id == bob.id
        assert res.speaker.sticky is False
        active_ids = {s.id for s in res.active_speakers}
        assert active_ids == {alice.id, bob.id}

        # Zone 3: < 0.35 on >= 2.0s -> unknown (clears current_speaker)
        res = tracker.apply_observation(dev, matched_user=bob, confidence=0.25, duration_s=2.3, cold_wake=False)
        assert res.speaker is None
        assert res.agent_payload()["speaker"] == "unknown"
        assert {s.id for s in res.active_speakers} == {alice.id, bob.id}

    assert any("speaker_id: device=dev-living-room" in rec.message and "zone=latch" in rec.message for rec in caplog.records)
    assert any("zone=reject_unknown" in rec.message for rec in caplog.records)

    # Standby / conversation end resets device state cleanly
    tracker.reset_device(dev)
    cleared = tracker.get_state(dev)
    assert cleared.speaker is None
    assert cleared.active_speakers == ()


def test_kaldi_fbank_cmvn_and_povey_properties() -> None:
    import numpy as np

    pcm_1s = _make_sine_pcm16(1.0, freq_hz=440.0, sample_rate=16000)
    feats = user_embedder.extract_fbank(pcm_1s, sample_rate=16000)
    # snip_edges=True: 1 + (16000 - 400) // 160 = 98 frames
    assert feats.shape == (98, 80)
    assert feats.dtype == np.float32
    assert np.all(np.isfinite(feats))
    # Per-utterance CMVN -> each mel bin mean is ~0
    assert float(np.max(np.abs(feats.mean(axis=0)))) < 1e-4
    # Povey window endpoints are 0 and peak is 1
    win = user_embedder._povey_window(400)
    assert float(win[0]) == 0.0
    assert abs(float(win[200]) - 1.0) < 1e-3


async def test_live_speaker_tap_contiguous_pcm_and_early_refinement_passes() -> None:
    from vauxr.realtime.speaker_tap import LiveSpeakerTap

    alice = user_store.create("Alice")
    user_store.set_voiceprints(alice.id, [[1.0, 0.0, 0.0, 0.0]])
    fake = _FakeEmbedder([1.0, 0.0, 0.0, 0.0])
    user_embedder.set_embedder(fake)

    events: list[dict[str, object]] = []

    async def _send(evt: dict[str, object]) -> bool:
        events.append(evt)
        return True

    tap = LiveSpeakerTap("dev-live", _send)
    silent_20ms = bytes(640)
    voiced_20ms = _make_sine_pcm16(0.02, freq_hz=440.0)

    # Leading silence is ignored before speech onset
    for _ in range(10):
        tap.feed_audio(silent_20ms, 16000, 1)
    assert len(fake.calls) == 0

    # First voiced frame starts contiguous buffering; quiet mid-speech frames are KEPT
    tap.feed_audio(voiced_20ms, 16000, 1)
    for idx in range(49):  # +0.98s -> total 1.00s contiguous (mix of quiet & voiced)
        tap.feed_audio(silent_20ms if idx % 3 == 0 else voiced_20ms, 16000, 1)

    await asyncio.sleep(0.05)
    # Early ~1.0s pass fired without waiting for turn end!
    assert len(fake.calls) == 1
    assert fake.calls[0][0] == 32000  # exact 1.0s contiguous PCM (no dropped frames)
    assert len(events) == 1
    assert events[0]["speaker"]["id"] == alice.id  # type: ignore[index]

    # Continue streaming to >= 2.5s -> triggers refinement pass
    for _ in range(75):  # +1.50s -> total 2.50s
        tap.feed_audio(voiced_20ms, 16000, 1)
    await asyncio.sleep(0.05)
    assert len(fake.calls) == 2
    assert fake.calls[1][0] == 80000  # exact 2.5s contiguous PCM
    assert len(events) == 2
    tap.close()


def test_tracker_identify_pcm_with_fake_embedder() -> None:
    alice = user_store.create("Alice")
    user_store.set_voiceprints(alice.id, [[1.0, 0.0, 0.0, 0.0]])
    fake = _FakeEmbedder([0.95, 0.1, 0.0, 0.0])
    tracker = SpeakerTracker(embedder=fake)

    pcm_2s = _make_sine_pcm16(2.0)
    res = tracker.identify_pcm("dev-1", pcm_2s, sample_rate=16000, cold_wake=True)
    assert res.speaker is not None
    assert res.speaker.id == alice.id
    assert res.speaker.confidence >= 0.90
    assert res.control_event()["type"] == "speaker.identified"


async def test_users_http_api_crud_avatar_and_voiceprint(tmp_path: Path) -> None:
    from PIL import Image

    fake = _FakeEmbedder([0.6, 0.8, 0.0, 0.0])
    user_embedder.set_embedder(fake)

    app = make_http_app()
    base_headers = {"Host": "localhost:8080", "Origin": "http://localhost:8080"}

    async with TestClient(TestServer(app)) as client:
        # Unauthenticated rejected before login
        unauth = await client.get("/api/users", headers=base_headers)
        assert unauth.status == 401

        service = client.app[OWNER]
        code = service.console_claim()
        claim = await (await client.post("/api/auth/claim", headers=base_headers, json={"code": code})).json()
        await client.post(
            "/api/auth/save",
            headers=base_headers,
            json={"saved": True, "save_acknowledgement": claim["save_acknowledgement"]},
        )
        login_resp = await client.post(
            "/api/auth/login",
            headers=base_headers,
            json={"operator_token": claim["operator_token"]},
        )
        assert login_resp.status == 200
        login_body = await login_resp.json()
        cname = next(iter(login_resp.cookies.keys()))
        auth_headers = {
            **base_headers,
            "Cookie": f"{cname}={login_resp.cookies[cname].value}",
            "X-CSRF-Token": login_body["csrf_token"],
        }

        # Create user
        resp = await client.post("/api/users", json={"name": "Jordan"}, headers=auth_headers)
        assert resp.status == 201
        created = await resp.json()
        uid = created["id"]
        assert created["name"] == "Jordan"
        assert created["has_voiceprint"] is False

        # List users
        resp = await client.get("/api/users", headers=auth_headers)
        assert resp.status == 200
        listed = await resp.json()
        assert len(listed) == 1
        assert listed[0]["id"] == uid

        # Rename user
        resp = await client.patch(f"/api/users/{uid}", json={"name": "Jordan K."}, headers=auth_headers)
        assert resp.status == 200
        assert (await resp.json())["name"] == "Jordan K."

        # Upload avatar
        img_buf = io.BytesIO()
        Image.new("RGBA", (32, 32), (120, 80, 200, 255)).save(img_buf, format="PNG")
        resp = await client.post(
            f"/api/users/{uid}/avatar",
            data=img_buf.getvalue(),
            headers={**auth_headers, "Content-Type": "image/png"},
        )
        assert resp.status == 200
        avatar_meta = await resp.json()
        assert avatar_meta["avatar_url"] == f"/api/users/{uid}/avatar"

        resp = await client.get(f"/api/users/{uid}/avatar", headers=auth_headers)
        assert resp.status == 200
        assert resp.content_type == "image/png"

        # Delete avatar
        resp = await client.delete(f"/api/users/{uid}/avatar", headers=auth_headers)
        assert resp.status == 200
        assert not user_avatars.path(uid).exists()

        # Enroll voiceprint (JSON base64 multi-sample)
        wav1 = base64.b64encode(_make_wav(1.6, 300.0)).decode("ascii")
        wav2 = base64.b64encode(_make_wav(1.8, 320.0)).decode("ascii")
        resp = await client.post(
            f"/api/users/{uid}/voiceprint",
            json={"samples": [wav1, wav2], "replace": True},
            headers=auth_headers,
        )
        assert resp.status == 200
        enrolled = await resp.json()
        assert enrolled["has_voiceprint"] is True
        assert enrolled["sample_count"] == 2

        # Verify raw audio is NEVER written to disk
        data_dir = tmp_path / "data"
        wav_files = list(data_dir.rglob("*.wav")) + list(data_dir.rglob("*.pcm"))
        assert wav_files == []

        # Clear voiceprint
        resp = await client.delete(f"/api/users/{uid}/voiceprint", headers=auth_headers)
        assert resp.status == 200
        cleared = await resp.json()
        assert cleared["has_voiceprint"] is False
        assert cleared["sample_count"] == 0

        # Delete user
        resp = await client.delete(f"/api/users/{uid}", headers=auth_headers)
        assert resp.status == 200
        resp = await client.get("/api/users", headers=auth_headers)
        assert await resp.json() == []


async def test_pipeline_parallel_speaker_id_and_agent_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    alice = user_store.create("Alice")
    user_store.set_voiceprints(alice.id, [[1.0, 0.0, 0.0, 0.0]])
    user_embedder.set_embedder(_FakeEmbedder([1.0, 0.0, 0.0, 0.0]))

    sent_frames: list[dict[str, object]] = []

    class _FakeWs:
        closed = False

        async def send_str(self, data: str) -> None:
            sent_frames.append(json.loads(data))

        async def send_bytes(self, _data: bytes) -> None:
            pass

    captured_agent_frames: list[dict[str, object]] = []

    class _FakeAgentWs:
        closed = False

        async def send_str(self, data: str) -> None:
            captured_agent_frames.append(json.loads(data))

    async def _fake_transcribe(_chunks: list[bytes], **_kwargs: object) -> str:
        return "Turn on the lights"

    monkeypatch.setattr("vauxr.pipeline.transcribe", _fake_transcribe)

    ws = _FakeWs()
    agent_server = AgentServer()
    # Wire a minimal connected openclaw agent stub into AgentServer
    from vauxr.agents.registry import Agent
    from vauxr.agents.server import _Connection

    fake_agent = Agent(id="ag-1", name="TestAgent", type="openclaw", active=True, createdAt="2026-01-01T00:00:00Z")
    conn = _Connection(_FakeAgentWs())  # type: ignore[arg-type]
    conn.authenticated = True
    conn.agent = fake_agent
    agent_server._connections[fake_agent.id] = conn
    monkeypatch.setattr("vauxr.agents.registry.get_for_device", lambda _d: fake_agent)
    monkeypatch.setattr("vauxr.agents.server.current", lambda _p: True)

    async def _fake_synth(*_args: object, **_kwargs: object):
        if False:
            yield b""

    monkeypatch.setattr("vauxr.pipeline.synthesize", _fake_synth)

    abort = asyncio.Event()
    pcm_2s = _make_sine_pcm16(2.0)

    # Complete the agent response quickly once the transcript arrives
    async def _reply_soon() -> None:
        for _ in range(50):
            listener = agent_server.get_response_listener("dev-kitchen")
            if listener is not None and captured_agent_frames:
                listener["on_delta"]("run-1", "Done.")
                listener["on_end"]("run-1")
                return
            await asyncio.sleep(0.01)

    reply_task = asyncio.create_task(_reply_soon())
    await run_voice_turn(
        "dev-kitchen",
        [pcm_2s],
        ws,
        None,
        agent_server,
        abort,
    )
    await reply_task

    # Browser/device received speaker.identified control event
    speaker_events = [f for f in sent_frames if f.get("type") == "speaker.identified"]
    assert len(speaker_events) == 1
    assert speaker_events[0]["speaker"]["id"] == alice.id  # type: ignore[index]
    assert speaker_events[0]["speaker"]["name"] == "Alice"  # type: ignore[index]

    # AgentServer transcript frame carries speaker + active_speakers
    assert len(captured_agent_frames) == 1
    frame = captured_agent_frames[0]
    assert frame["type"] == "agent.transcript"
    assert frame["speaker"]["id"] == alice.id  # type: ignore[index]
    assert frame["speaker"]["sticky"] is False  # type: ignore[index]
    assert len(frame["active_speakers"]) == 1  # type: ignore[arg-type]

    # Turn ended with follow_up=False, so conversation sticky state was cleanly reset
    assert get_tracker().get_state("dev-kitchen").speaker is None


def test_sticky_speaker_180s_ttl_expiry() -> None:
    alice = user_store.create("Alice")
    bob = user_store.create("Bob")
    user_store.set_voiceprints(alice.id, [[1.0, 0.0, 0.0, 0.0]])
    user_store.set_voiceprints(bob.id, [[0.0, 1.0, 0.0, 0.0]])

    now = [1000.0]
    tracker = SpeakerTracker(clock=lambda: now[0])
    dev = "dev-ttl"

    # Latch Alice at t=1000
    res = tracker.apply_observation(dev, matched_user=alice, confidence=0.80, duration_s=1.5, cold_wake=True)
    assert res.speaker is not None and res.speaker.id == alice.id

    # At t=1100 (+100s), Bob latches; both Alice and Bob are in active_speakers
    now[0] = 1100.0
    res = tracker.apply_observation(dev, matched_user=bob, confidence=0.82, duration_s=1.5, cold_wake=False)
    assert res.speaker is not None and res.speaker.id == bob.id
    assert {s.id for s in res.active_speakers} == {alice.id, bob.id}

    # At t=1185 (+185s after Alice, +85s after Bob): Alice is pruned, Bob remains sticky
    now[0] = 1185.0
    state = tracker.get_state(dev)
    assert state.speaker is not None and state.speaker.id == bob.id
    assert [s.id for s in state.active_speakers] == [bob.id]

    # At t=1280 (+180s after Bob): Bob's sticky state expires and Zone 2 returns unknown
    now[0] = 1280.0
    expired = tracker.apply_observation(dev, matched_user=bob, confidence=0.40, duration_s=0.8, cold_wake=False)
    assert expired.speaker is None
    assert expired.active_speakers == ()


async def test_standby_realtime_pause_resets_tracker_and_emits_clear(monkeypatch: pytest.MonkeyPatch) -> None:
    from vauxr.devices import registry as device_registry
    from vauxr.server import ConnectionCtx, _realtime_pause

    alice = user_store.create("Alice")
    user_store.set_voiceprints(alice.id, [[1.0, 0.0, 0.0, 0.0]])

    dev = "dev-standby"
    get_tracker().apply_observation(dev, matched_user=alice, confidence=0.85, duration_s=1.5, cold_wake=True)
    assert get_tracker().get_state(dev).speaker is not None

    sent: list[dict[str, object]] = []

    class _FakeWs:
        closed = False

        async def send_str(self, data: str) -> None:
            sent.append(json.loads(data))

    class _FakeEntry:
        ws = _FakeWs()
        state = "listening"

    monkeypatch.setattr(device_registry, "get", lambda d: _FakeEntry() if d == dev else None)
    monkeypatch.setattr(device_registry, "set_state", lambda _d, _s: None)

    ctx = ConnectionCtx(device_id=dev)
    _realtime_pause(ctx)
    await asyncio.sleep(0.02)

    assert get_tracker().get_state(dev).speaker is None
    assert any(
        msg.get("type") == "speaker.identified" and msg.get("speaker") == "unknown"
        for msg in sent
    )
