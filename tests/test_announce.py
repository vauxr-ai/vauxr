"""Phase 13: HTTP announce + device.command + agent CRUD endpoints."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer

import vauxr.agents.registry as agent_registry
import vauxr.announcements as announcements
import vauxr.buttons as buttons
import vauxr.config as cfg_mod
import vauxr.devices.registry as registry
import vauxr.speech.wyoming_tts as wyoming_tts
from tests.auth_helpers import create_agent, owner_headers
from vauxr.server import APP_STATE, make_app


class FakeWs:
    def __init__(self) -> None:
        self.text: list[str] = []
        self.binary: list[bytes] = []
        self.closed = False

    async def send_str(self, data: str) -> None:
        self.text.append(data)

    async def send_bytes(self, data: bytes) -> None:
        self.binary.append(bytes(data))


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    cfg_mod.reset_config()
    monkeypatch.setenv("OWNER_HTTPS_ORIGIN", "https://owner.example")
    monkeypatch.setenv("OWNER_TRUSTED_PROXIES", "127.0.0.1/32")
    monkeypatch.setenv("DEVICE_TOKEN", "tok-X")
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    from tests.auth_helpers import seed
    from vauxr.auth.policy import Role
    seed("tok-X", Role.OWNER, "owner")
    monkeypatch.setenv("OPENCLAW_URL", "")
    registry.reset()
    agent_registry._reset_for_tests()
    agent_registry.load()

    # Stub TTS so we don't talk to a real Piper.
    async def fake_synth(text: str, **_k):
        for _ in range(3):
            yield b"\x00\x01" * 50

    monkeypatch.setattr(wyoming_tts, "synthesize", fake_synth)
    monkeypatch.setattr(announcements, "synthesize", fake_synth)
    monkeypatch.setattr(announcements, "_ANNOUNCEMENT_DRAIN_MARGIN", 0)
    monkeypatch.setattr(announcements, "_ANNOUNCEMENT_CHECK", .005)

    yield
    registry.reset()
    agent_registry._reset_for_tests()
    cfg_mod.reset_config()


@pytest.fixture
async def client() -> AsyncIterator[TestClient]:
    app = make_app()
    server = TestServer(app)
    async with TestClient(server) as c:
        yield c


def _auth(client) -> dict[str, str]:
    return owner_headers(client)


def _now() -> datetime:
    return datetime(2026, 5, 17, 12, 0, 0, tzinfo=UTC)


# --- announce ---


async def test_announce_unknown_device_404(client: TestClient) -> None:
    res = await client.post("/api/devices/no-such/announce", headers=_auth(client), json={"text": "hi"})
    assert res.status == 404


async def _post_announce(client: TestClient, device: str, text: str):
    return await client.post(f"/api/devices/{device}/announce", headers=_auth(client), json={"text": text})


async def _wait_for_idle_worker(device: str) -> None:
    async with asyncio.timeout(1):
        while device in announcements._announcement_queues:
            await asyncio.sleep(.005)


async def test_busy_queue_shares_fifo_with_button_and_isolated_by_device(client, monkeypatch):
    seen = []

    async def synth(text, *, device_id, on_sample_rate, **kwargs):
        seen.append((device_id, text))
        on_sample_rate(48000)
        yield b"\0\0"

    monkeypatch.setattr(announcements, "synthesize", synth)
    ws = FakeWs()
    entry = registry.register("dev1", ws)
    registry.set_state("dev1", "listening")
    voice_owner = entry.abort_event = asyncio.Event()
    registry.update_config("dev1", {"button_actions": {"double_press": {"kind": "announce", "text": "two"}}})
    registry.register("dev2", FakeWs())
    res = await _post_announce(client, "dev1", "one")
    assert res.status == 202
    assert await res.json() == {"ok": True, "status": "queued"}
    await buttons.handle_device_button(
        device_id="dev1", button="action", gesture="double_press", openclaw_client=None,
        agent_server=client.server.app[APP_STATE].agent_server,
    )
    assert (await _post_announce(client, "dev1", "three")).status == 202
    assert (await _post_announce(client, "dev2", "independent")).status == 200
    assert seen == [("dev2", "independent")]
    assert entry.abort_event is voice_owner and not voice_owner.is_set()
    assert ws.text == ws.binary == []
    registry.set_state("dev1", "processing")
    await asyncio.sleep(.015)
    assert ws.text == ws.binary == []

    # The next wake can register again using the same socket and binding.
    entry = registry.register("dev1", ws)
    registry.set_state("dev1", "listening")
    await asyncio.sleep(.015)
    assert ws.text == ws.binary == []
    registry.set_state("dev1", "idle")
    await _wait_for_idle_worker("dev1")
    assert seen == [("dev2", "independent"), ("dev1", "one"), ("dev1", "two"), ("dev1", "three")]
    assert all(frame[0] == 0x03 for frame in ws.binary)
    assert [json.loads(message)["type"] for message in ws.text] == ["audio.start", "audio.end"] * 3
    assert entry.state == "idle" and entry.abort_event is None


async def test_queue_bound_and_disconnect(client, monkeypatch):
    monkeypatch.setattr(announcements, "ANNOUNCEMENT_LIMIT", 2)
    ws = FakeWs()
    registry.register("dev1", ws)
    registry.set_state("dev1", "speaking")

    assert (await _post_announce(client, "dev1", "one")).status == 202
    assert (await _post_announce(client, "dev1", "two")).status == 202
    assert (await _post_announce(client, "dev1", "three")).status == 429
    assert ws.text == ws.binary == []

    registry.unregister("dev1", ws)
    replacement = FakeWs()
    registry.register("dev1", replacement)
    await _wait_for_idle_worker("dev1")
    assert replacement.text == replacement.binary == []
    assert (await _post_announce(client, "dev1", "new connection")).status == 200
    assert replacement.binary and not ws.binary


async def test_queued_announcement_survives_more_than_30_seconds(client):
    ws = FakeWs()
    registry.register("dev1", ws)
    registry.set_state("dev1", "speaking")
    assert (await _post_announce(client, "dev1", "still waiting")).status == 202
    await asyncio.sleep(31)
    assert ws.text == ws.binary == []
    registry.set_state("dev1", "idle")
    await _wait_for_idle_worker("dev1")
    assert ws.binary


async def test_warm_quiet_waits_for_voice_and_held_followup(client, monkeypatch):
    from types import SimpleNamespace

    from tests.auth_helpers import seed
    from vauxr.agents import announce_handler
    from vauxr.auth.policy import Role
    from vauxr.auth.service import authenticate
    from vauxr.realtime.session import get_manager

    seed("speaker-credential", Role.DEVICE, "dev1")
    ws = FakeWs()
    registry.register("dev1", ws, principal=authenticate("speaker-credential"))
    activity = SimpleNamespace(state="output")
    session = SimpleNamespace(
        is_peer_live=lambda: True, _live_service=SimpleNamespace(device_activity=activity),
        _reply_active=lambda: False, _awaiting_reply=False, _turn_active=False, _mic_paused=False,
    )
    monkeypatch.setitem(get_manager()._sessions, "dev1", session)
    handler = client.server.app[APP_STATE].agent_server._announce_handler
    statuses = []
    held = asyncio.Event()
    playing = asyncio.Event()
    release = asyncio.Event()

    async def report(result):
        statuses.append(result["status"])
        if result["status"] == "held":
            held.set()

    async def play(entry, text, valid, *, follow_up):
        assert follow_up is False
        assert valid()
        playing.set()
        await release.wait()
        return "played"

    monkeypatch.setattr(announce_handler, "_play", play)
    await handler.submit(object(), {
        "type": "agent.followup", "deviceId": "dev1", "idempotencyKey": "one", "text": "follow-up",
    }, lambda: True, report)
    await asyncio.wait_for(held.wait(), 1)

    assert (await _post_announce(client, "dev1", "after follow-up")).status == 202
    await asyncio.sleep(.015)
    assert ws.text == ws.binary == [] and not playing.is_set()
    activity.state = "quiet"
    session._mic_paused = True
    await asyncio.wait_for(playing.wait(), 1)
    assert ws.text == ws.binary == [] and statuses == ["held"]
    release.set()

    await _wait_for_idle_worker("dev1")
    assert statuses == ["held", "played"]
    assert session._mic_paused and activity.state == "quiet"
    assert ws.binary and [json.loads(msg) for msg in ws.text] == [{"type": "audio.end"}]


async def test_new_voice_cancels_a_draining_announcement_without_stale_end(client, monkeypatch):
    started = asyncio.Event()
    closed = asyncio.Event()

    async def synth(text, *, on_sample_rate, **kwargs):
        if text == "queued":
            on_sample_rate(48000)
            yield b"\0\0"
            started.set()
            try:
                await asyncio.Future()
            finally:
                closed.set()
        else:
            yield b"\1\0"

    monkeypatch.setattr(announcements, "synthesize", synth)
    ws = FakeWs()
    registry.register("dev1", ws)
    registry.set_state("dev1", "listening")
    assert (await _post_announce(client, "dev1", "queued")).status == 202
    registry.set_state("dev1", "idle")
    await asyncio.wait_for(started.wait(), 1)
    assert (await _post_announce(client, "dev1", "later")).status == 202
    replacement = registry.register("dev1", ws)
    registry.set_state("dev1", "listening")
    await asyncio.wait_for(closed.wait(), 1)
    assert replacement.state == "listening"
    assert [json.loads(msg)["type"] for msg in ws.text] == ["audio.start"]
    assert len(ws.binary) == 1

    registry.set_state("dev1", "idle")
    await _wait_for_idle_worker("dev1")
    assert len(ws.binary) == 2
    assert [json.loads(msg)["type"] for msg in ws.text] == ["audio.start", "audio.end"]


async def test_announce_missing_text_400(client: TestClient) -> None:
    registry.register("dev1", ws=FakeWs())
    res = await client.post("/api/devices/dev1/announce", headers=_auth(client), json={})
    assert res.status == 400


async def test_announce_sends_audio_frames_and_end(client: TestClient) -> None:
    ws = FakeWs()
    registry.register("dev1", ws=ws)
    res = await client.post("/api/devices/dev1/announce", headers=_auth(client), json={"text": "hello"})
    assert res.status == 200
    # All binary frames have type 0x03 (push audio).
    assert ws.binary
    for frame in ws.binary:
        assert frame[0] == 0x03
    # audio.end fired.
    end_msgs = [json.loads(t) for t in ws.text if "audio.end" in t]
    assert any(m.get("type") == "audio.end" for m in end_msgs)


async def test_announce_passes_hello_output_sample_rate(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = FakeWs()
    registry.register("dev1", ws=ws)
    registry.set_hello_info("dev1", platform="satellite1")
    registry.apply_output_sample_rate("dev1", {}, platform="satellite1")

    seen: dict[str, Any] = {}

    async def fake_synth(text: str, **k: Any):
        seen["target_rate"] = k.get("target_rate")
        yield b"\x00\x01" * 50

    monkeypatch.setattr(announcements, "synthesize", fake_synth)

    res = await client.post("/api/devices/dev1/announce", headers=_auth(client), json={"text": "hello"})
    assert res.status == 200
    assert seen["target_rate"] == 48000


# --- device command ---


async def test_command_unknown_device(client: TestClient) -> None:
    res = await client.post("/api/devices/no/command", headers=_auth(client), json={"command": "mute"})
    assert res.status == 404


async def test_command_invalid_command(client: TestClient) -> None:
    registry.register("dev1", ws=FakeWs())
    res = await client.post(
        "/api/devices/dev1/command", headers=_auth(client), json={"command": "nope"}
    )
    assert res.status == 400


async def test_command_missing_command(client: TestClient) -> None:
    registry.register("dev1", ws=FakeWs())
    res = await client.post("/api/devices/dev1/command", headers=_auth(client), json={})
    assert res.status == 400


async def test_command_forwards_to_device(client: TestClient) -> None:
    ws = FakeWs()
    registry.register("dev1", ws=ws)
    res = await client.post(
        "/api/devices/dev1/command",
        headers=_auth(client),
        json={"command": "set_volume", "params": {"level": 0.7}},
    )
    assert res.status == 200
    sent = [json.loads(t) for t in ws.text]
    cmd = next(m for m in sent if m.get("type") == "device.control")
    assert cmd["command"] == "set_volume"
    assert cmd["params"] == {"level": 0.7}


async def test_command_ota_requires_url(client: TestClient) -> None:
    registry.register("dev1", ws=FakeWs())
    res = await client.post(
        "/api/devices/dev1/command", headers=_auth(client), json={"command": "ota"}
    )
    assert res.status == 400
    body = await res.json()
    assert "url" in body["error"]


async def test_command_ota_rejects_non_http_url(client: TestClient) -> None:
    registry.register("dev1", ws=FakeWs())
    res = await client.post(
        "/api/devices/dev1/command",
        headers=_auth(client),
        json={"command": "ota", "params": {"url": "ftp://x/fw.bin"}},
    )
    assert res.status == 400


async def test_command_ota_forwards_url(client: TestClient) -> None:
    ws = FakeWs()
    registry.register("dev1", ws=ws)
    url = "http://192.168.1.10:8080/firmware/satellite1.bin"
    res = await client.post(
        "/api/devices/dev1/command",
        headers=_auth(client),
        json={"command": "ota", "params": {"url": url}},
    )
    assert res.status == 200
    sent = [json.loads(t) for t in ws.text]
    cmd = next(m for m in sent if m.get("type") == "device.control")
    assert cmd == {"type": "device.control", "command": "ota", "params": {"url": url}}


async def test_command_set_barge_in_persists_and_is_not_forwarded(client: TestClient) -> None:
    ws = FakeWs()
    registry.register("dev1", ws=ws)
    res = await client.post(
        "/api/devices/dev1/command",
        headers=_auth(client),
        json={"command": "set_barge_in", "params": {"enabled": False}},
    )
    assert res.status == 200
    body = await res.json()
    assert body["ok"] is True
    assert body["barge_in"] is False
    assert registry.get_config_for("dev1")["barge_in"] is False
    assert not any("device.control" in t for t in ws.text)


async def test_command_set_barge_in_requires_enabled(client: TestClient) -> None:
    registry.register("dev1", ws=FakeWs())
    res = await client.post(
        "/api/devices/dev1/command",
        headers=_auth(client),
        json={"command": "set_barge_in"},
    )
    assert res.status == 400


async def test_command_set_barge_in_rejects_non_bool(client: TestClient) -> None:
    registry.register("dev1", ws=FakeWs())
    res = await client.post(
        "/api/devices/dev1/command",
        headers=_auth(client),
        json={"command": "set_barge_in", "params": {"enabled": "no"}},
    )
    assert res.status == 400


async def test_firmware_serves_bin(client: TestClient, tmp_path: Path) -> None:
    fw_dir = tmp_path / "firmware"
    fw_dir.mkdir()
    (fw_dir / "satellite1.bin").write_bytes(b"ESPFW")
    res = await client.get("/firmware/satellite1.bin", headers=_auth(client))
    assert res.status == 200
    assert await res.read() == b"ESPFW"


async def test_firmware_missing_is_404(client: TestClient) -> None:
    res = await client.get("/firmware/missing.bin", headers=_auth(client))
    assert res.status == 404


async def test_firmware_rejects_non_bin_name(client: TestClient) -> None:
    res = await client.get("/firmware/secret.txt", headers=_auth(client))
    assert res.status == 404


# --- PATCH /api/devices/{id} ---


async def test_patch_device_updates_config(client: TestClient) -> None:
    entry = registry.register("dev1", ws=FakeWs())
    entry.last_seen = _now()
    res = await client.patch(
        "/api/devices/dev1",
        headers=_auth(client),
        json={"name": "Kitchen", "voice": True, "follow_up_mode": "always"},
    )
    assert res.status == 200
    body = await res.json()
    assert body["name"] == "Kitchen"
    assert body["config"]["name"] == "Kitchen"
    assert body["config"]["voice"] is True
    assert body["config"]["follow_up_mode"] == "always"


async def test_patch_device_barge_in(client: TestClient) -> None:
    registry.register("dev1", ws=FakeWs())
    res = await client.patch(
        "/api/devices/dev1", headers=_auth(client), json={"barge_in": False}
    )
    assert res.status == 200
    body = await res.json()
    assert body["config"]["barge_in"] is False


async def test_patch_device_invalid_barge_in(client: TestClient) -> None:
    registry.register("dev1", ws=FakeWs())
    res = await client.patch("/api/devices/dev1", headers=_auth(client), json={"barge_in": "off"})
    assert res.status == 400


async def test_patch_device_invalid_follow_up_mode(client: TestClient) -> None:
    registry.register("dev1", ws=FakeWs())
    res = await client.patch(
        "/api/devices/dev1", headers=_auth(client), json={"follow_up_mode": "garbage"}
    )
    assert res.status == 400


async def test_patch_device_invalid_name_type(client: TestClient) -> None:
    registry.register("dev1", ws=FakeWs())
    res = await client.patch("/api/devices/dev1", headers=_auth(client), json={"name": 5})
    assert res.status == 400


async def test_patch_unknown_device_404(client: TestClient) -> None:
    res = await client.patch("/api/devices/missing", headers=_auth(client), json={"name": "x"})
    assert res.status == 404


async def test_patch_button_actions(client: TestClient) -> None:
    registry.register("dev1", ws=FakeWs())
    res = await client.patch(
        "/api/devices/dev1",
        headers=_auth(client),
        json={
            "button_actions": {
                "double_press": {"kind": "prompt", "text": "lights off"},
                "long_press": {"kind": "command", "command": "mute"},
            }
        },
    )
    assert res.status == 200
    body = await res.json()
    assert body["config"]["button_actions"] == {
        "double_press": {"kind": "prompt", "text": "lights off"},
        "long_press": {"kind": "command", "command": "mute"},
    }
    assert registry.get_config_for("dev1")["button_actions"]["long_press"]["command"] == "mute"


async def test_patch_button_actions_invalid(client: TestClient) -> None:
    registry.register("dev1", ws=FakeWs())
    res = await client.patch(
        "/api/devices/dev1",
        headers=_auth(client),
        json={"button_actions": {"double_press": {"kind": "prompt"}}},
    )
    assert res.status == 400


# --- /api/agents CRUD ---


async def test_list_agents_empty(client: TestClient) -> None:
    res = await client.get("/api/agents", headers=_auth(client))
    assert res.status == 200
    assert await res.json() == []


@pytest.mark.parametrize("method,path", [
    ("POST", "/api/agents"),
    ("POST", "/api/agents/missing/rotate"),
])
async def test_agent_lifecycle_is_explicitly_unshipped(client, method, path):
    res = await client.request(method, path, headers=_auth(client), json={"name": "X"})
    assert res.status == 501
    assert await res.json() == {"error": "operation not implemented"}
    assert agent_registry.get_all() == []


async def test_activate_agent(client):
    created, _ = await create_agent("X")
    res = await client.post(f"/api/agents/{created.id}/activate", headers=_auth(client))
    assert res.status == 200
