"""Unit tests for in-process HumanIdentifier, 3-zone confidence, 180s TTL, migration, and /api/humans."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import logging
import math
import struct
import wave
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from vauxr.agents.server import AgentServer
from vauxr.config import EnvVars, reset_config
from vauxr.humans import avatars as human_avatars
from vauxr.humans import embedder as human_embedder
from vauxr.humans import store as human_store
from vauxr.humans.identifier import (
    STICKY_WINDOW_S,
    HumanIdentifier,
    get_human_identifier,
    reset_human_identifier,
)
from vauxr.pipeline import run_voice_turn
from vauxr.web.owner import OWNER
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
    """Deterministic embedder mapping audio to unit vectors."""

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
    human_store.reset_for_tests()
    reset_human_identifier()
    human_embedder.set_embedder(None)
    yield data_dir
    human_embedder.set_embedder(None)
    reset_human_identifier()
    human_store.reset_for_tests()
    reset_config()


def test_humans_store_crud_and_voiceprint_normalization(tmp_path: Path) -> None:
    created = human_store.create("Alice")
    assert created.id.startswith("hum_")
    assert created.name == "Alice"
    assert not created.has_voiceprint
    assert created.sample_count == 0

    renamed = human_store.rename(created.id, "Alice M.")
    assert renamed is not None
    assert renamed.name == "Alice M."

    # Multi-sample voiceprints are L2-normalized on persistence
    updated = human_store.set_voiceprints(created.id, [[3.0, 4.0, 0.0], [0.0, 5.0, 0.0]], replace=True)
    assert updated is not None
    assert updated.has_voiceprint
    assert updated.sample_count == 2
    assert math.isclose(updated.voiceprints[0][0], 0.6, rel_tol=1e-5)
    assert math.isclose(updated.voiceprints[0][1], 0.8, rel_tol=1e-5)

    # Reload from disk preserves data in humans.json
    human_store.reset_for_tests()
    reloaded = human_store.get_by_id(created.id)
    assert reloaded is not None
    assert reloaded.name == "Alice M."
    assert reloaded.sample_count == 2
    assert (tmp_path / "data" / "humans.json").exists()

    cleared = human_store.clear_voiceprints(created.id)
    assert cleared is not None
    assert not cleared.has_voiceprint

    assert human_store.remove(created.id) is True
    assert human_store.get_by_id(created.id) is None


def test_legacy_users_json_and_avatars_migrate_seamlessly(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    legacy_id = "usr_legacy12345678"
    legacy_payload = {
        "version": 1,
        "users": [
            {
                "id": legacy_id,
                "name": "Morgan",
                "created_at": "2026-01-01T00:00:00Z",
                "voiceprints": [[3.0, 4.0, 0.0]],
            }
        ],
    }
    (data_dir / "users.json").write_text(json.dumps(legacy_payload), encoding="utf-8")
    legacy_avatar_dir = data_dir / "user-avatars"
    legacy_avatar_dir.mkdir()
    avatar_file = hashlib.sha256(legacy_id.encode()).hexdigest() + ".png"
    (legacy_avatar_dir / avatar_file).write_bytes(b"PNGDATA")

    humans = human_store.get_all()
    assert len(humans) == 1
    assert humans[0].id == legacy_id
    assert humans[0].name == "Morgan"
    assert humans[0].has_voiceprint
    assert math.isclose(humans[0].voiceprints[0][0], 0.6, rel_tol=1e-5)
    assert (data_dir / "humans.json").exists()
    assert (data_dir / "human-avatars" / avatar_file).read_bytes() == b"PNGDATA"
    meta = human_avatars.metadata(legacy_id)
    assert meta["avatar_url"] == f"/api/humans/{legacy_id}/avatar"


def test_embedder_decode_fbank_and_graceful_fallback(tmp_path: Path) -> None:
    wav_stereo_48k = _make_wav(1.0, freq_hz=300.0, sample_rate=48000, channels=2)
    pcm, sr = human_embedder.decode_audio_to_pcm16(wav_stereo_48k)
    assert sr == 16000
    assert abs(human_embedder.pcm16_duration_seconds(pcm, sr) - 1.0) < 0.05

    feats = human_embedder.extract_fbank(pcm, sample_rate=16000)
    assert feats.ndim == 2
    assert feats.shape[1] == 80
    assert feats.shape[0] > 50

    embedder = human_embedder.OnnxHumanEmbedder(weights_path=tmp_path / "missing.onnx")
    assert embedder.is_ready() is False
    assert embedder.embed_pcm16(pcm, sample_rate=16000) is None


def test_three_zone_confidence_and_multi_human_sticky_state(caplog: pytest.LogCaptureFixture) -> None:
    alice = human_store.create("Alice")
    bob = human_store.create("Bob")
    human_store.set_voiceprints(alice.id, [[1.0, 0.0, 0.0, 0.0]])
    human_store.set_voiceprints(bob.id, [[0.0, 1.0, 0.0, 0.0]])

    identifier = HumanIdentifier()
    dev = "dev-living-room"

    with caplog.at_level(logging.INFO, logger="vauxr.humans.identifier"):
        # Cold wake with short speech (< 1.0s) -> unknown
        res = identifier.apply_observation(dev, matched_human=alice, confidence=0.85, duration_s=0.7, cold_wake=True)
        assert res.human is None
        assert res.agent_payload()["human"] == "unknown"

        # Cold wake with medium confidence (0.35-0.45) -> unknown
        res = identifier.apply_observation(dev, matched_human=alice, confidence=0.44, duration_s=2.0, cold_wake=True)
        assert res.human is None

        # Cold wake with ambiguous runner-up margin (< 0.10) -> unknown
        res = identifier.apply_observation(
            dev,
            matched_human=alice,
            confidence=0.60,
            duration_s=1.2,
            cold_wake=True,
            runner_up_confidence=0.55,
            runner_up_name="Bob",
        )
        assert res.human is None

        # Zone 1: >= 0.45 on >= 1.0s with >= 0.10 margin -> latch Alice
        res = identifier.apply_observation(
            dev,
            matched_human=alice,
            confidence=0.62,
            duration_s=1.1,
            cold_wake=True,
            runner_up_confidence=0.30,
            runner_up_name="Bob",
        )
        assert res.human is not None
        assert res.human.id == alice.id
        assert res.human.sticky is False
        assert len(res.active_humans) == 1
        assert res.active_humans[0].id == alice.id

        # Zone 2a: Short speech (< 1.0s) mid-conversation -> hold sticky Alice
        res = identifier.apply_observation(dev, matched_human=None, confidence=0.10, duration_s=0.6, cold_wake=False)
        assert res.human is not None
        assert res.human.id == alice.id
        assert res.human.sticky is True

        # Zone 2b: Medium confidence (0.35-0.45) mid-conversation -> hold sticky Alice
        res = identifier.apply_observation(dev, matched_human=bob, confidence=0.44, duration_s=2.2, cold_wake=False)
        assert res.human is not None
        assert res.human.id == alice.id
        assert res.human.sticky is True

        # Zone 2c: Ambiguous runner-up margin mid-conversation -> hold sticky Alice
        res = identifier.apply_observation(
            dev,
            matched_human=bob,
            confidence=0.58,
            duration_s=1.5,
            cold_wake=False,
            runner_up_confidence=0.54,
            runner_up_name="Alice",
        )
        assert res.human is not None
        assert res.human.id == alice.id
        assert res.human.sticky is True

        # Multi-human: Bob speaks with >= 0.45 on >= 1.0s and clear margin -> latches Bob
        res = identifier.apply_observation(
            dev,
            matched_human=bob,
            confidence=0.72,
            duration_s=1.2,
            cold_wake=False,
            runner_up_confidence=0.30,
            runner_up_name="Alice",
        )
        assert res.human is not None
        assert res.human.id == bob.id
        assert res.human.sticky is False
        assert {h.id for h in res.active_humans} == {alice.id, bob.id}

        # Zone 3: < 0.35 on >= 2.0s -> unknown (clears current_human)
        res = identifier.apply_observation(dev, matched_human=bob, confidence=0.25, duration_s=2.3, cold_wake=False)
        assert res.human is None
        assert res.agent_payload()["human"] == "unknown"
        assert {h.id for h in res.active_humans} == {alice.id, bob.id}

    assert any("human_id: device=dev-living-room" in rec.message and "zone=latch" in rec.message for rec in caplog.records)
    assert any("zone=reject_unknown" in rec.message for rec in caplog.records)

    # Standby / conversation end resets device state cleanly
    identifier.reset_device(dev)
    cleared = identifier.get_state(dev)
    assert cleared.human is None
    assert cleared.active_humans == ()


def test_kaldi_fbank_cmvn_and_povey_properties() -> None:
    import numpy as np

    pcm_1s = _make_sine_pcm16(1.0, freq_hz=440.0, sample_rate=16000)
    feats = human_embedder.extract_fbank(pcm_1s, sample_rate=16000)
    assert feats.shape == (98, 80)
    assert feats.dtype == np.float32
    assert np.all(np.isfinite(feats))
    assert float(np.max(np.abs(feats.mean(axis=0)))) < 1e-4
    win = human_embedder._povey_window(400)
    assert float(win[0]) == 0.0
    assert abs(float(win[200]) - 1.0) < 1e-3


async def test_live_human_identifier_tap_contiguous_pcm_and_early_refinement_passes() -> None:
    from vauxr.realtime.human_identifier_tap import LiveHumanIdentifierTap

    alice = human_store.create("Alice")
    human_store.set_voiceprints(alice.id, [[1.0, 0.0, 0.0, 0.0]])
    fake = _FakeEmbedder([1.0, 0.0, 0.0, 0.0])
    human_embedder.set_embedder(fake)

    events: list[dict[str, object]] = []

    async def _send(evt: dict[str, object]) -> bool:
        events.append(evt)
        return True

    tap = LiveHumanIdentifierTap("dev-live", _send)
    silent_20ms = bytes(640)
    voiced_20ms = _make_sine_pcm16(0.02, freq_hz=440.0)

    for _ in range(10):
        tap.feed_audio(silent_20ms, 16000, 1)
    assert len(fake.calls) == 0

    tap.feed_audio(voiced_20ms, 16000, 1)
    for idx in range(49):
        tap.feed_audio(silent_20ms if idx % 3 == 0 else voiced_20ms, 16000, 1)

    await asyncio.sleep(0.05)
    assert len(fake.calls) == 1
    assert fake.calls[0][0] == 32000
    assert len(events) == 1
    assert events[0]["type"] == "human.identified"
    assert events[0]["human"]["id"] == alice.id  # type: ignore[index]

    for _ in range(75):
        tap.feed_audio(voiced_20ms, 16000, 1)
    await asyncio.sleep(0.05)
    assert len(fake.calls) == 2
    assert fake.calls[1][0] == 80000
    assert len(events) == 2

    # Continue to 5.0s extended refinement pass (125 more 20ms frames = 2.5s -> 5.0s)
    for _ in range(125):
        tap.feed_audio(voiced_20ms, 16000, 1)
    await asyncio.sleep(0.05)
    assert len(fake.calls) == 3
    assert fake.calls[2][0] == 160000
    assert len(events) == 3

    # Additional audio after 5.0s is ignored and does not trigger another pass
    for _ in range(50):
        tap.feed_audio(voiced_20ms, 16000, 1)
    await asyncio.sleep(0.05)
    assert len(fake.calls) == 3
    assert len(events) == 3
    tap.close()


def test_latch_threshold_and_runner_up_margin_boundaries() -> None:
    alice = human_store.create("Alice")
    bob = human_store.create("Bob")
    human_store.set_voiceprints(alice.id, [[1.0, 0.0, 0.0, 0.0]])
    human_store.set_voiceprints(bob.id, [[0.0, 1.0, 0.0, 0.0]])

    identifier = HumanIdentifier()
    dev = "dev-threshold"

    # 0.44 (< 0.45) holds unknown on cold wake even with clear margin
    res = identifier.apply_observation(
        dev,
        matched_human=alice,
        confidence=0.44,
        duration_s=1.5,
        cold_wake=True,
        runner_up_confidence=0.20,
        runner_up_name="Bob",
    )
    assert res.human is None

    # 0.46 (>= 0.45) with >= 0.10 margin latches
    res = identifier.apply_observation(
        dev,
        matched_human=alice,
        confidence=0.46,
        duration_s=1.5,
        cold_wake=True,
        runner_up_confidence=0.35,
        runner_up_name="Bob",
    )
    assert res.human is not None
    assert res.human.id == alice.id
    assert res.human.sticky is False

    # 0.50 vs 0.41 (margin 0.09 < 0.10) holds unknown on cold wake
    res = identifier.apply_observation(
        dev,
        matched_human=alice,
        confidence=0.50,
        duration_s=1.5,
        cold_wake=True,
        runner_up_confidence=0.41,
        runner_up_name="Bob",
    )
    assert res.human is None

    # 0.50 vs 0.39 (margin 0.11 >= 0.10) latches
    res = identifier.apply_observation(
        dev,
        matched_human=alice,
        confidence=0.50,
        duration_s=1.5,
        cold_wake=True,
        runner_up_confidence=0.39,
        runner_up_name="Bob",
    )
    assert res.human is not None
    assert res.human.id == alice.id
    assert res.human.sticky is False


async def test_extended_5s_pass_latches_when_earlier_passes_did_not_and_skips_on_early_turn_end() -> None:
    from vauxr.realtime.human_identifier_tap import LiveHumanIdentifierTap

    alice = human_store.create("Alice")
    human_store.set_voiceprints(alice.id, [[1.0, 0.0, 0.0, 0.0]])

    class _ProgressiveEmbedder(_FakeEmbedder):
        def embed_pcm16(
            self,
            pcm16: bytes,
            sample_rate: int = 16000,
            *,
            allow_download: bool = False,
        ) -> list[float] | None:
            self.calls.append((len(pcm16), sample_rate))
            # Return medium/low confidence (< 0.45) below 5.0s, high confidence at >= 5.0s
            if len(pcm16) < 160000:
                return [0.40, 0.9165, 0.0, 0.0]
            return [0.95, 0.3122, 0.0, 0.0]

    progressive = _ProgressiveEmbedder()
    human_embedder.set_embedder(progressive)

    events: list[dict[str, object]] = []

    async def _send(evt: dict[str, object]) -> bool:
        events.append(evt)
        return True

    tap = LiveHumanIdentifierTap("dev-5s", _send)
    voiced_20ms = _make_sine_pcm16(0.02, freq_hz=440.0)

    # 1.0s pass (50 frames) and 2.5s pass (75 more frames) -> still unknown
    for _ in range(125):
        tap.feed_audio(voiced_20ms, 16000, 1)
    await asyncio.sleep(0.05)
    assert len(progressive.calls) == 2
    assert len(events) == 2
    assert events[0]["human"] == "unknown"
    assert events[1]["human"] == "unknown"

    # 5.0s pass (125 more frames) -> latches Alice
    for _ in range(125):
        tap.feed_audio(voiced_20ms, 16000, 1)
    await asyncio.sleep(0.05)
    assert len(progressive.calls) == 3
    assert progressive.calls[2][0] == 160000
    assert len(events) == 3
    assert events[2]["human"]["id"] == alice.id  # type: ignore[index]

    # Turn ending before 5.0s (e.g. 3.2s) flushes at 3.2s and never fires a 5.0s pass
    progressive.calls.clear()
    events.clear()
    tap.reset_turn()
    for _ in range(160):  # 3.2s: triggers 1.0s, 2.5s, then flush at 3.2s
        tap.feed_audio(voiced_20ms, 16000, 1)
    tap.flush_turn()
    await asyncio.sleep(0.05)
    assert [bytes_len for bytes_len, _sr in progressive.calls] == [32000, 80000, 102400]
    assert len(events) == 3
    tap.close()


def test_identifier_identify_pcm_with_fake_embedder() -> None:
    alice = human_store.create("Alice")
    human_store.set_voiceprints(alice.id, [[1.0, 0.0, 0.0, 0.0]])
    fake = _FakeEmbedder([0.95, 0.1, 0.0, 0.0])
    identifier = HumanIdentifier(embedder=fake)

    pcm_2s = _make_sine_pcm16(2.0)
    res = identifier.identify_pcm("dev-1", pcm_2s, sample_rate=16000, cold_wake=True)
    assert res.human is not None
    assert res.human.id == alice.id
    assert res.human.confidence >= 0.90
    assert res.control_event()["type"] == "human.identified"


async def test_humans_http_api_crud_avatar_and_voiceprint(tmp_path: Path) -> None:
    from PIL import Image

    fake = _FakeEmbedder([0.6, 0.8, 0.0, 0.0])
    human_embedder.set_embedder(fake)

    app = make_http_app()
    base_headers = {"Host": "localhost:8080", "Origin": "http://localhost:8080"}

    async with TestClient(TestServer(app)) as client:
        unauth = await client.get("/api/humans", headers=base_headers)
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

        resp = await client.post("/api/humans", json={"name": "Jordan"}, headers=auth_headers)
        assert resp.status == 201
        created = await resp.json()
        hid = created["id"]
        assert created["name"] == "Jordan"
        assert created["has_voiceprint"] is False

        resp = await client.get("/api/humans", headers=auth_headers)
        assert resp.status == 200
        listed = await resp.json()
        assert len(listed) == 1
        assert listed[0]["id"] == hid

        resp = await client.patch(f"/api/humans/{hid}", json={"name": "Jordan K."}, headers=auth_headers)
        assert resp.status == 200
        assert (await resp.json())["name"] == "Jordan K."

        img_buf = io.BytesIO()
        Image.new("RGBA", (32, 32), (120, 80, 200, 255)).save(img_buf, format="PNG")
        resp = await client.post(
            f"/api/humans/{hid}/avatar",
            data=img_buf.getvalue(),
            headers={**auth_headers, "Content-Type": "image/png"},
        )
        assert resp.status == 200
        avatar_meta = await resp.json()
        assert avatar_meta["avatar_url"] == f"/api/humans/{hid}/avatar"

        resp = await client.get(f"/api/humans/{hid}/avatar", headers=auth_headers)
        assert resp.status == 200
        assert resp.content_type == "image/png"

        resp = await client.delete(f"/api/humans/{hid}/avatar", headers=auth_headers)
        assert resp.status == 200
        assert not human_avatars.path(hid).exists()

        wav1 = base64.b64encode(_make_wav(1.6, 300.0)).decode("ascii")
        wav2 = base64.b64encode(_make_wav(1.8, 320.0)).decode("ascii")
        resp = await client.post(
            f"/api/humans/{hid}/voiceprint",
            json={"samples": [wav1, wav2], "replace": True},
            headers=auth_headers,
        )
        assert resp.status == 200
        enrolled = await resp.json()
        assert enrolled["has_voiceprint"] is True
        assert enrolled["sample_count"] == 2

        data_dir = tmp_path / "data"
        wav_files = list(data_dir.rglob("*.wav")) + list(data_dir.rglob("*.pcm"))
        assert wav_files == []

        resp = await client.delete(f"/api/humans/{hid}/voiceprint", headers=auth_headers)
        assert resp.status == 200
        cleared = await resp.json()
        assert cleared["has_voiceprint"] is False
        assert cleared["sample_count"] == 0

        resp = await client.delete(f"/api/humans/{hid}", headers=auth_headers)
        assert resp.status == 200
        resp = await client.get("/api/humans", headers=auth_headers)
        assert await resp.json() == []


async def test_pipeline_parallel_human_id_and_agent_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    alice = human_store.create("Alice")
    human_store.set_voiceprints(alice.id, [[1.0, 0.0, 0.0, 0.0]])
    human_embedder.set_embedder(_FakeEmbedder([1.0, 0.0, 0.0, 0.0]))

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

    human_events = [f for f in sent_frames if f.get("type") == "human.identified"]
    assert len(human_events) == 1
    assert human_events[0]["human"]["id"] == alice.id  # type: ignore[index]
    assert human_events[0]["human"]["name"] == "Alice"  # type: ignore[index]

    assert len(captured_agent_frames) == 1
    frame = captured_agent_frames[0]
    assert frame["type"] == "agent.transcript"
    assert frame["human"]["id"] == alice.id  # type: ignore[index]
    assert frame["human"]["sticky"] is False  # type: ignore[index]
    assert len(frame["active_humans"]) == 1  # type: ignore[arg-type]

    assert get_human_identifier().get_state("dev-kitchen").human is None


def test_sticky_human_180s_ttl_expiry() -> None:
    alice = human_store.create("Alice")
    bob = human_store.create("Bob")
    human_store.set_voiceprints(alice.id, [[1.0, 0.0, 0.0, 0.0]])
    human_store.set_voiceprints(bob.id, [[0.0, 1.0, 0.0, 0.0]])

    now = [1000.0]
    identifier = HumanIdentifier(clock=lambda: now[0])
    assert STICKY_WINDOW_S == 180.0
    dev = "dev-ttl"

    res = identifier.apply_observation(dev, matched_human=alice, confidence=0.80, duration_s=1.5, cold_wake=True)
    assert res.human is not None and res.human.id == alice.id

    now[0] = 1100.0
    res = identifier.apply_observation(dev, matched_human=bob, confidence=0.82, duration_s=1.5, cold_wake=False)
    assert res.human is not None and res.human.id == bob.id
    assert {h.id for h in res.active_humans} == {alice.id, bob.id}

    now[0] = 1185.0
    state = identifier.get_state(dev)
    assert state.human is not None and state.human.id == bob.id
    assert [h.id for h in state.active_humans] == [bob.id]

    now[0] = 1280.0
    expired = identifier.apply_observation(dev, matched_human=bob, confidence=0.40, duration_s=0.8, cold_wake=False)
    assert expired.human is None
    assert expired.active_humans == ()


async def test_standby_realtime_pause_resets_identifier_and_emits_clear(monkeypatch: pytest.MonkeyPatch) -> None:
    from vauxr.devices import registry as device_registry
    from vauxr.server import ConnectionCtx, _realtime_pause

    alice = human_store.create("Alice")
    human_store.set_voiceprints(alice.id, [[1.0, 0.0, 0.0, 0.0]])

    dev = "dev-standby"
    get_human_identifier().apply_observation(dev, matched_human=alice, confidence=0.85, duration_s=1.5, cold_wake=True)
    assert get_human_identifier().get_state(dev).human is not None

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

    assert get_human_identifier().get_state(dev).human is None
    assert any(
        msg.get("type") == "human.identified" and msg.get("human") == "unknown"
        for msg in sent
    )
