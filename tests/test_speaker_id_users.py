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


def test_three_zone_confidence_and_multi_speaker_sticky_state() -> None:
    alice = user_store.create("Alice")
    bob = user_store.create("Bob")
    user_store.set_voiceprints(alice.id, [[1.0, 0.0, 0.0, 0.0]])
    user_store.set_voiceprints(bob.id, [[0.0, 1.0, 0.0, 0.0]])

    tracker = SpeakerTracker()
    dev = "dev-living-room"

    # Cold wake with short speech (< 1.5s) -> unknown
    res = tracker.apply_observation(dev, matched_user=alice, confidence=0.92, duration_s=1.0, cold_wake=True)
    assert res.speaker is None
    assert res.agent_payload()["speaker"] == "unknown"

    # Cold wake with medium confidence (0.50-0.70) -> unknown
    res = tracker.apply_observation(dev, matched_user=alice, confidence=0.62, duration_s=2.0, cold_wake=True)
    assert res.speaker is None

    # Zone 1: >= 0.70 on >= 1.5s -> latch Alice
    res = tracker.apply_observation(dev, matched_user=alice, confidence=0.84, duration_s=1.8, cold_wake=True)
    assert res.speaker is not None
    assert res.speaker.id == alice.id
    assert res.speaker.sticky is False
    assert len(res.active_speakers) == 1
    assert res.active_speakers[0].id == alice.id

    # Zone 2a: Short speech (< 1.5s) mid-conversation -> hold sticky Alice
    res = tracker.apply_observation(dev, matched_user=None, confidence=0.10, duration_s=0.9, cold_wake=False)
    assert res.speaker is not None
    assert res.speaker.id == alice.id
    assert res.speaker.sticky is True

    # Zone 2b: Medium confidence (0.50-0.70) mid-conversation -> hold sticky Alice
    res = tracker.apply_observation(dev, matched_user=bob, confidence=0.60, duration_s=2.2, cold_wake=False)
    assert res.speaker is not None
    assert res.speaker.id == alice.id
    assert res.speaker.sticky is True

    # Multi-speaker: Bob speaks with >= 0.70 on >= 1.5s -> latches Bob, keeps both in active_speakers
    res = tracker.apply_observation(dev, matched_user=bob, confidence=0.88, duration_s=1.9, cold_wake=False)
    assert res.speaker is not None
    assert res.speaker.id == bob.id
    assert res.speaker.sticky is False
    active_ids = {s.id for s in res.active_speakers}
    assert active_ids == {alice.id, bob.id}

    # Zone 3: < 0.50 on >= 2.0s -> unknown (clears current_speaker)
    res = tracker.apply_observation(dev, matched_user=bob, confidence=0.32, duration_s=2.3, cold_wake=False)
    assert res.speaker is None
    assert res.agent_payload()["speaker"] == "unknown"
    # Active room speakers remain until conversation ends/standby
    assert {s.id for s in res.active_speakers} == {alice.id, bob.id}

    # Standby / conversation end resets device state cleanly
    tracker.reset_device(dev)
    cleared = tracker.get_state(dev)
    assert cleared.speaker is None
    assert cleared.active_speakers == ()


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
