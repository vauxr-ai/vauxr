"""Phase 2: config + auth + utils."""

from __future__ import annotations

import pytest

import vauxr.config as cfg_mod


@pytest.fixture(autouse=True)
def _reset(monkeypatch: pytest.MonkeyPatch):
    cfg_mod.reset_config()
    for name in ("STT_URL", "TTS_URL", "TTS_VOICE"):
        monkeypatch.delenv(name, raising=False)
    # The Node version requires DEVICE_TOKEN; default it for tests that
    # don't override.
    monkeypatch.setenv("DEVICE_TOKEN", "test-device-token")
    yield
    cfg_mod.reset_config()


def test_load_config_defaults(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPENCLAW_URL", raising=False)
    monkeypatch.delenv("OPENCLAW_TOKEN", raising=False)
    monkeypatch.delenv("WHISPER_URL", raising=False)
    monkeypatch.delenv("PIPER_URL", raising=False)
    monkeypatch.delenv("PIPER_VOICE", raising=False)
    monkeypatch.delenv("WS_PORT", raising=False)
    monkeypatch.delenv("HTTP_PORT", raising=False)
    monkeypatch.delenv("STREAMING_TTS_IDLE_PAUSE_MS", raising=False)
    monkeypatch.delenv("VAUXR_DATA_DIR", raising=False)
    monkeypatch.delenv("VAUXR_CONFIG_DIR", raising=False)
    monkeypatch.setenv("DATA_DIR", "/ignored/legacy/data")
    monkeypatch.delenv("LOG_LEVEL", raising=False)

    c = cfg_mod.load_config()
    assert c.openclaw.url == ""
    assert c.openclaw.token == ""
    assert c.agent.ws_path == "/agent"
    assert c.device.token == "test-device-token"
    assert c.data_dir == "./data"
    assert c.config_dir == "."
    assert c.stt.host == "127.0.0.1"
    assert c.stt.port == 10300
    assert c.tts.host == "127.0.0.1"
    assert c.tts.port == 10200
    assert c.tts.voice == "en_US-libritts_r-medium"
    assert c.ws.port == 8765
    assert c.http.port == 8080
    assert c.streaming_tts.idle_pause_ms == 1000
    assert c.log_level == "info"
    assert c.realtime.enabled is True
    assert c.realtime.stun_url == ""


def test_load_config_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCLAW_URL", "wss://openclaw.example:18789")
    monkeypatch.setenv("OPENCLAW_TOKEN", "tok-abc")
    monkeypatch.setenv("WHISPER_URL", "tcp://whisper-host:9999")
    monkeypatch.setenv("PIPER_URL", "tcp://piper-host:1234")
    monkeypatch.setenv("PIPER_VOICE", "en_US-amy-medium")
    monkeypatch.setenv("WS_PORT", "9999")
    monkeypatch.setenv("HTTP_PORT", "9090")
    monkeypatch.setenv("STREAMING_TTS_IDLE_PAUSE_MS", "777")
    monkeypatch.setenv("VAUXR_DATA_DIR", "/var/lib/vauxr")
    monkeypatch.setenv("LOG_LEVEL", "debug")

    c = cfg_mod.load_config()
    assert c.openclaw.url == "wss://openclaw.example:18789"
    assert c.openclaw.token == "tok-abc"
    assert c.stt == cfg_mod.WyomingEndpoint("whisper-host", 9999)
    assert c.tts.host == "piper-host"
    assert c.tts.port == 1234
    assert c.tts.voice == "en_US-amy-medium"
    assert c.ws.port == 9999
    assert c.http.port == 9090
    assert c.streaming_tts.idle_pause_ms == 777
    assert c.data_dir == "/var/lib/vauxr"
    assert c.log_level == "debug"


def test_load_config_missing_device_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEVICE_TOKEN", raising=False)
    assert cfg_mod.load_config().device.token == ""


def test_parse_wyoming_url_without_tcp_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    # The Node parser strips a leading `tcp://` but otherwise accepts plain
    # `host:port`. Match that behavior.
    monkeypatch.setenv("WHISPER_URL", "plain:5555")
    c = cfg_mod.load_config()
    assert c.stt == cfg_mod.WyomingEndpoint("plain", 5555)


def test_get_config_caches(monkeypatch: pytest.MonkeyPatch) -> None:
    a = cfg_mod.get_config()
    monkeypatch.setenv("DEVICE_TOKEN", "different")
    b = cfg_mod.get_config()
    assert a is b  # cached
    cfg_mod.reset_config()
    c = cfg_mod.get_config()
    assert c is not a


@pytest.mark.parametrize("neutral", [True, False])
def test_neutral_speech_env_precedence_and_empty_fallback(monkeypatch, neutral):
    for name, legacy, old, new in (
        ("STT_URL", "WHISPER_URL", "old-stt:11001", "new-stt:11002"),
        ("TTS_URL", "PIPER_URL", "old-tts:12001", "new-tts:12002"),
        ("TTS_VOICE", "PIPER_VOICE", "old-voice", "new-voice"),
    ):
        monkeypatch.setenv(legacy, old)
        monkeypatch.setenv(name, new if neutral else "")
    cfg = cfg_mod.load_config()
    assert cfg.stt == cfg_mod.WyomingEndpoint("new-stt" if neutral else "old-stt", 11002 if neutral else 11001)
    assert cfg.tts.host == ("new-tts" if neutral else "old-tts")
    assert cfg.tts.port == (12002 if neutral else 12001)
    assert cfg.tts.voice == ("new-voice" if neutral else "old-voice")


@pytest.mark.parametrize("value", [None, ""])
def test_empty_speech_environment_retains_defaults(monkeypatch, value):
    for name in ("STT_URL", "TTS_URL", "TTS_VOICE", "WHISPER_URL", "PIPER_URL", "PIPER_VOICE"):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    cfg = cfg_mod.load_config()
    assert cfg.stt == cfg_mod.WyomingEndpoint("127.0.0.1", 10300)
    assert cfg.tts == cfg_mod.WyomingTTSConfig("127.0.0.1", 10200, "en_US-libritts_r-medium")


def test_neutral_speech_environment_without_legacy_values(monkeypatch):
    for name in ("WHISPER_URL", "PIPER_URL", "PIPER_VOICE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("STT_URL", "tcp://recognizer-east:10400")
    monkeypatch.setenv("TTS_URL", "tcp://speaker-east:10401")
    monkeypatch.setenv("TTS_VOICE", "narrator-b")
    cfg = cfg_mod.load_config()
    assert cfg.stt == cfg_mod.WyomingEndpoint("recognizer-east", 10400)
    assert cfg.tts == cfg_mod.WyomingTTSConfig("speaker-east", 10401, "narrator-b")


def test_json_precedence_across_runtime_sections(monkeypatch, tmp_path):
    for name, value in {
        "HTTP_PORT": "8443", "HTTPS_PORT": "8080", "HTTPS_ENABLED": "0",
        "HTTPS_CERT_FILE": "/old/cert", "HTTPS_KEY_FILE": "/old/key",
        "OWNER_HTTP_ORIGIN": "http://localhost:8080", "OWNER_TRUSTED_PROXIES": "bad-cidr",
        "STT_URL": "unparseable", "PIPER_VOICE": "old", "REALTIME_AUDIO_DIAGNOSTICS": "0",
        "VAUXR_RECORD_DIR": "/old/recordings", "VAUXR_TELEMETRY_ENABLED": "true",
    }.items():
        monkeypatch.setenv(name, value)
    from vauxr.config_files import write_json

    write_json(tmp_path / "config" / "config.json", {
        "server": {"http_port": 8080},
        "owner": {"origin": "https://voice.example:8443", "trusted_proxies": []},
        "tls": {"enabled": True, "port": 8443, "cert_file": "/tls/cert", "key_file": "/tls/key"},
        "speech": {"stt_url": "tcp://[::1]:10302", "tts_voice": "new"},
        "realtime": {"audio_diagnostics": True, "record_dir": ""},
        "telemetry": {"enabled": False},
    })
    cfg = cfg_mod.load_config()
    assert cfg.http.port == 8080
    assert cfg.owner == cfg_mod.OwnerConfig("https://voice.example:8443")
    assert (cfg.tls.port, cfg.tls.cert, cfg.tls.key) == (8443, "/tls/cert", "/tls/key")
    assert cfg.stt == cfg_mod.WyomingEndpoint("::1", 10302)
    assert cfg.tts.voice == "new"
    assert cfg.realtime.audio_diagnostics is True
    assert cfg.realtime.record_dir == ""
    assert cfg.telemetry_enabled is False


def test_initialize_does_not_persist_environment_values_or_secrets(monkeypatch, tmp_path):
    monkeypatch.setenv("HTTP_PORT", "8070")
    monkeypatch.setenv("REALTIME_ENABLED", "0")
    monkeypatch.setenv("OPENCLAW_TOKEN", "synthetic-secret-do-not-persist")
    cfg_mod.initialize_config()
    assert cfg_mod.get_config().http.port == 8070
    assert "synthetic-secret-do-not-persist" not in repr(cfg_mod.get_config())
    assert "test-device-token" not in repr(cfg_mod.get_config())
    assert '"pairing"' in (tmp_path / "config" / "config.json").read_text()
    assert "synthetic-secret-do-not-persist" not in (tmp_path / "config" / "config.json").read_text()
    monkeypatch.setenv("HTTP_PORT", "8071")
    monkeypatch.setenv("REALTIME_ENABLED", "1")
    cfg_mod.reset_config()
    assert cfg_mod.get_config().http.port == 8071
    assert cfg_mod.get_config().realtime.enabled is True


@pytest.mark.parametrize("payload", [
    {"openclaw": {"token": "sensitive-placeholder"}},
    {"speech": {"stt_url": "tcp://user:sensitive-placeholder@localhost:10300"}},
    {"owner": {"origin": "https://[sensitive-placeholder]"}},
    {"tls": {"api_key": "sensitive-placeholder"}},
])
def test_invalid_secrets_rejected_without_value_in_diagnostics(payload, tmp_path, caplog):
    from vauxr.config_files import ConfigError, write_json

    write_json(tmp_path / "config" / "config.json", payload)
    with pytest.raises(ConfigError) as exc:
        cfg_mod.load_config()
    assert "sensitive-placeholder" not in str(exc.value) + caplog.text


async def test_json_config_starts_server_and_owner_uses_same_origin(
    monkeypatch, tmp_path, unused_tcp_port_factory,
):
    import asyncio
    import os
    import sys
    from pathlib import Path

    import aiohttp

    from vauxr.config_files import write_json

    http, ws = unused_tcp_port_factory(), unused_tcp_port_factory()
    origin = f"http://127.0.0.1:{http}"
    write_json(tmp_path / "config" / "config.json", {
        "server": {"http_port": http, "ws_port": ws, "log_level": "warning"},
        "owner": {"origin": origin},
        "realtime": {"enabled": False},
        "telemetry": {"enabled": False},
    })
    monkeypatch.setenv("HTTP_PORT", "invalid-but-overridden")
    monkeypatch.setenv("LOG_LEVEL", "invalid-but-overridden")
    monkeypatch.setenv("OWNER_HTTP_ORIGIN", "http://legacy.example")
    source = Path(__file__).resolve().parents[1] / "src"
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "vauxr", env={**os.environ, "PYTHONPATH": str(source)},
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    try:
        request_timeout = aiohttp.ClientTimeout(total=2)
        async with aiohttp.ClientSession(timeout=request_timeout) as client, asyncio.timeout(10):
            while proc.returncode is None:
                try:
                    async with client.get(origin + "/api/auth/status") as response:
                        assert response.status == 200
                    break
                except aiohttp.ClientConnectorError:
                    await asyncio.sleep(0.05)
            else:
                assert proc.stdout is not None
                pytest.fail((await proc.stdout.read()).decode())
            async with client.ws_connect(f"http://127.0.0.1:{ws}/device"):
                pass
    finally:
        if proc.returncode is None:
            proc.terminate()
        try:
            await asyncio.wait_for(proc.communicate(), timeout=5)
        except TimeoutError:
            proc.kill()
            await proc.communicate()


def test_seed_json_never_replaces_existing_file(tmp_path):
    from vauxr.config_files import seed_json

    path = tmp_path / "config" / "config.json"
    seed_json(path, {"first": True})
    original = path.stat()
    seed_json(path, {"first": False})
    assert '"first": true' in path.read_text()
    assert path.stat().st_ino == original.st_ino
    assert list(path.parent.iterdir()) == [path]


def test_initialize_creates_separate_roots_and_preserves_provisioned_file(monkeypatch, tmp_path):
    from vauxr.provisioning.pairing_audio import DEFAULT_PROMPTS, load_prompts, save_prompts

    config_dir, data_dir = tmp_path / "nested" / "config", tmp_path / "state" / "data"
    monkeypatch.setenv("VAUXR_CONFIG_DIR", str(config_dir))
    monkeypatch.setenv("VAUXR_DATA_DIR", str(data_dir))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "ignored"))
    assert not config_dir.exists() and not data_dir.exists()

    cfg_mod.initialize_config()
    path = config_dir / "config.json"
    assert path.is_file() and data_dir.is_dir()
    assert not (tmp_path / "ignored").exists()
    assert not (data_dir / path.name).exists()
    assert load_prompts() == DEFAULT_PROMPTS

    path.write_bytes(b'{"server":{"http_port":9080}}\n')
    path.chmod(0o444)
    config_dir.chmod(0o555)
    snapshot = path.stat()
    try:
        cfg_mod.reset_config()
        cfg_mod.initialize_config()
        assert cfg_mod.get_config().http.port == 9080
        prompts = {"intro": "Ready to pair", "code": "Code: {code}"}
        save_prompts(prompts)
        assert load_prompts() == prompts
        assert (data_dir / "pairing-overrides.json").is_file()
        assert path.read_bytes() == b'{"server":{"http_port":9080}}\n'
        assert (path.stat().st_ino, path.stat().st_mtime_ns, path.stat().st_mode) == (
            snapshot.st_ino, snapshot.st_mtime_ns, snapshot.st_mode,
        )
        assert list(config_dir.iterdir()) == [path]
    finally:
        config_dir.chmod(0o755)


@pytest.mark.parametrize("override", ["none", "config", "data"])
def test_fresh_startup_uses_independent_sibling_defaults(monkeypatch, tmp_path, override):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VAUXR_CONFIG_DIR", raising=False)
    monkeypatch.delenv("VAUXR_DATA_DIR", raising=False)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "legacy"))
    if override == "config":
        monkeypatch.setenv("VAUXR_CONFIG_DIR", str(tmp_path / "custom-config"))
    if override == "data":
        monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path / "custom-data"))
    cfg_mod.initialize_config()
    config_dir = tmp_path / "custom-config" if override == "config" else tmp_path
    data_dir = tmp_path / ("custom-data" if override == "data" else "data")
    assert (config_dir / "config.json").is_file()
    assert data_dir.is_dir()
    assert not (tmp_path / "config").exists()
    assert not (data_dir / "config" / "config.json").exists()
    assert not (tmp_path / "legacy").exists()
    assert not (data_dir / "config.json").exists()
