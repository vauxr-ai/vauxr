"""Tests for server auth/enrollment/WS logs (zero secrets), CLI --log-level, and logs --level."""

from __future__ import annotations

import argparse
import contextlib
import io
import logging
import plistlib
import secrets
from pathlib import Path
from unittest import mock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

import vauxr.auth.service as auth_service
import vauxr.config as cfg_mod
from vauxr import cli, service
from vauxr.auth.owner import OwnerAuth
from vauxr.auth.policy import Role
from vauxr.auth.store import Credential, verifier
from vauxr.config_files import write_json
from vauxr.provisioning.enrollment import transcript
from vauxr.server import make_app
from vauxr.web.owner import COOKIE, LAN_COOKIE

ORIGIN = "http://127.0.0.1:8080"
HOST = "127.0.0.1:8080"
HEADERS = {"Host": HOST, "Origin": ORIGIN}


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data_dir = tmp_path / "data"
    config_dir = tmp_path / "config"
    data_dir.mkdir(parents=True, exist_ok=True)
    config_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("VAUXR_DATA_DIR", str(data_dir))
    monkeypatch.setenv("VAUXR_CONFIG_DIR", str(config_dir))
    monkeypatch.setenv("OWNER_HTTP_ORIGIN", ORIGIN)
    monkeypatch.setenv("REALTIME_ENABLED", "0")
    monkeypatch.delenv("OPERATOR_TOKEN", raising=False)
    monkeypatch.delenv("OWNER_HTTPS_ORIGIN", raising=False)
    monkeypatch.delenv("OWNER_TRUSTED_PROXIES", raising=False)
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    cfg_mod.reset_config()
    auth_service._store = None
    yield data_dir
    cfg_mod.reset_config()
    auth_service._store = None


def _seed_credential(token: str, role: Role, subject: str, *, enabled: bool = True) -> Credential:
    store = auth_service.get_store()
    cred = Credential(secrets.token_hex(16), role, subject, verifier(token), enabled=enabled)
    with store.transaction():
        store.replace((*store.records, cred))
    return cred


def _sign(key: Ed25519PrivateKey, challenge: dict, action: str) -> str:
    return key.sign(transcript(challenge, action)).hex()


async def test_owner_auth_warnings_milestones_and_zero_secret_leakage(
    isolated_env: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    secrets_seen: list[str] = []

    async with TestClient(TestServer(make_app())) as client:
        # 1. Host / Origin 403 rejections log rejected Host/Origin vs owner.origin.
        resp = await client.get("/api/auth/status", headers={"Host": "wrong.lan:8080"})
        assert resp.status == 403
        expected_host_msg = (
            f"owner request rejected (403): Host mismatch "
            f"(Host=['wrong.lan:8080'], expected={HOST!r} for owner.origin={ORIGIN!r})"
        )
        assert any(
            r.levelno == logging.WARNING and r.getMessage() == expected_host_msg
            for r in caplog.records
        )

        caplog.clear()
        rejected_origin = "http://evil.example:8080"
        resp = await client.post(
            "/api/auth/claim",
            headers={"Host": HOST, "Origin": rejected_origin},
            json={"code": "not-a-secret-yet"},
        )
        assert resp.status == 403
        expected_origin_msg = (
            f"owner request rejected (403): Origin mismatch "
            f"(Origin={rejected_origin!r}, expected owner.origin={ORIGIN!r})"
        )
        assert any(
            r.levelno == logging.WARNING and r.getMessage() == expected_origin_msg
            for r in caplog.records
        )

        # 2. /api/auth/claim with no active claim logs WARNING including data_dir path.
        caplog.clear()
        bad_code = "claim-secret-canary-001"
        secrets_seen.append(bad_code)
        resp = await client.post("/api/auth/claim", headers=HEADERS, json={"code": bad_code})
        assert resp.status == 400
        assert any(
            r.levelno == logging.WARNING
            and "no active claim" in r.getMessage()
            and str(isolated_env) in r.getMessage()
            for r in caplog.records
        )

        # 3. /api/auth/login while server is unclaimed logs WARNING.
        caplog.clear()
        bogus_token = "vx_op_" + "A" * 43
        secrets_seen.append(bogus_token)
        resp = await client.post("/api/auth/login", headers=HEADERS, json={"operator_token": bogus_token})
        assert resp.status == 400
        assert any(
            r.levelno == logging.WARNING and "not claimed" in r.getMessage()
            for r in caplog.records
        )

        # 4. /api/auth/save with no pending save logs WARNING.
        caplog.clear()
        bogus_ack = "ack-secret-canary-001"
        secrets_seen.append(bogus_ack)
        resp = await client.post(
            "/api/auth/save",
            headers=HEADERS,
            json={"save_acknowledgement": bogus_ack, "saved": True},
        )
        assert resp.status == 400
        assert any(
            r.levelno == logging.WARNING and "no pending save" in r.getMessage()
            for r in caplog.records
        )

        # 5. Generate real claim code, test invalid claim code, then claim + invalid ack + valid save.
        owner = OwnerAuth(auth_service.get_store(), origin=ORIGIN)
        claim_code = owner.console_claim(recover=False)
        secrets_seen.append(claim_code)

        caplog.clear()
        wrong_code = "wrong-claim-secret-002"
        secrets_seen.append(wrong_code)
        resp = await client.post("/api/auth/claim", headers=HEADERS, json={"code": wrong_code})
        assert resp.status == 400
        assert any(
            r.levelno == logging.WARNING and "invalid claim code" in r.getMessage()
            for r in caplog.records
        )

        caplog.clear()
        resp = await client.post("/api/auth/claim", headers=HEADERS, json={"code": claim_code})
        assert resp.status == 200
        claimed = await resp.json()
        op_token = claimed["operator_token"]
        save_ack = claimed["save_acknowledgement"]
        secrets_seen.extend([op_token, save_ack])

        # Invalid acknowledgement logs WARNING.
        caplog.clear()
        wrong_ack = "wrong-ack-secret-002"
        secrets_seen.append(wrong_ack)
        resp = await client.post(
            "/api/auth/save",
            headers=HEADERS,
            json={"save_acknowledgement": wrong_ack, "saved": True},
        )
        assert resp.status == 400
        assert any(
            r.levelno == logging.WARNING and "invalid acknowledgement" in r.getMessage()
            for r in caplog.records
        )

        # Valid save logs INFO milestone "owner claimed".
        caplog.clear()
        resp = await client.post(
            "/api/auth/save",
            headers=HEADERS,
            json={"save_acknowledgement": save_ack, "saved": True},
        )
        assert resp.status == 200
        assert any(
            r.levelno == logging.INFO and "owner claimed" in r.getMessage()
            for r in caplog.records
        )

        # Claiming again after already claimed logs WARNING.
        caplog.clear()
        resp = await client.post("/api/auth/claim", headers=HEADERS, json={"code": claim_code})
        assert resp.status == 400
        assert any(
            r.levelno == logging.WARNING and "already claimed" in r.getMessage()
            for r in caplog.records
        )

        # Login with invalid operator token logs WARNING.
        caplog.clear()
        resp = await client.post("/api/auth/login", headers=HEADERS, json={"operator_token": bogus_token})
        assert resp.status == 400
        assert any(
            r.levelno == logging.WARNING and "invalid operator token" in r.getMessage()
            for r in caplog.records
        )

        # Valid login logs INFO milestone; grab cookie + CSRF token.
        caplog.clear()
        resp = await client.post("/api/auth/login", headers=HEADERS, json={"operator_token": op_token})
        assert resp.status == 200
        login_body = await resp.json()
        csrf_token = login_body["csrf_token"]
        cookie_val = resp.cookies.get(LAN_COOKIE) or resp.cookies.get(COOKIE)
        assert cookie_val is not None
        secrets_seen.extend([csrf_token, cookie_val.value])
        assert any(
            r.levelno == logging.INFO and "owner login succeeded" in r.getMessage()
            for r in caplog.records
        )

        # CSRF mismatch on logout logs WARNING (403) without leaking CSRF value.
        caplog.clear()
        bad_csrf = "bad-csrf-secret-canary"
        secrets_seen.append(bad_csrf)
        resp = await client.post(
            "/api/auth/logout",
            headers={**HEADERS, "X-CSRF-Token": bad_csrf},
            json={},
        )
        assert resp.status == 403
        assert any(
            r.levelno == logging.WARNING and "CSRF token mismatch" in r.getMessage()
            for r in caplog.records
        )

        # Valid logout logs INFO milestone.
        caplog.clear()
        resp = await client.post(
            "/api/auth/logout",
            headers={**HEADERS, "X-CSRF-Token": csrf_token},
            json={},
        )
        assert resp.status == 200
        assert any(
            r.levelno == logging.INFO and "owner logout succeeded" in r.getMessage()
            for r in caplog.records
        )

        # Rate limit logs WARNING.
        caplog.clear()
        for _ in range(12):
            resp = await client.post("/api/auth/login", headers=HEADERS, json={"operator_token": bogus_token})
            if resp.status == 429:
                break
        assert resp.status == 429
        assert any(
            r.levelno == logging.WARNING and "rate limited" in r.getMessage()
            for r in caplog.records
        )

    # Assert ZERO secrets ever appeared in any log record (even at DEBUG).
    full_logs = caplog.text
    for secret in secrets_seen:
        assert secret not in full_logs


async def test_enrollment_and_lifecycle_warnings_and_milestones(
    isolated_env: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    secrets_seen: list[str] = []

    async with TestClient(TestServer(make_app())) as client:
        owner = OwnerAuth(auth_service.get_store(), origin=ORIGIN)
        claim_code = owner.console_claim(recover=False)
        claimed = owner.claim(claim_code)
        owner.acknowledge(claimed["save_acknowledgement"], True)
        secrets_seen.extend([claim_code, claimed["operator_token"], claimed["save_acknowledgement"]])

        login = await client.post(
            "/api/auth/login",
            headers=HEADERS,
            json={"operator_token": claimed["operator_token"]},
        )
        assert login.status == 200
        csrf = (await login.json())["csrf_token"]
        secrets_seen.append(csrf)
        owner_headers = {**HEADERS, "X-CSRF-Token": csrf}

        # Unknown enrollment request ID -> 404 WARNING.
        caplog.clear()
        resp = await client.post(
            "/api/enrollment/v1/deny",
            headers=owner_headers,
            json={"request_id": "a" * 32},
        )
        assert resp.status == 404
        assert any(
            r.levelno == logging.WARNING and "unknown request" in r.getMessage()
            for r in caplog.records
        )

        # Unknown device subject on lifecycle revoke -> 404 WARNING.
        caplog.clear()
        resp = await client.post(
            "/api/lifecycle/v1/revoke",
            headers=owner_headers,
            json={"operation_id": "1" * 32, "role": "device", "subject": "dev_missing"},
        )
        assert resp.status == 404
        assert any(
            r.levelno == logging.WARNING and "unknown device subject" in r.getMessage()
            for r in caplog.records
        )

        # Full browser enrollment -> INFO milestone "browser device enrolled: dev_...".
        key = Ed25519PrivateKey.generate()
        pub_hex = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()
        caplog.clear()
        req = await client.post(
            "/api/enrollment/v1/request",
            headers=owner_headers,
            json={"kind": "browser", "public_key": pub_hex, "display_name": "Desk Browser"},
        )
        assert req.status == 200
        challenge = await req.json()
        device_id = challenge["device_id"]

        # Calling redeem before prove/approve -> 409 invalid state WARNING.
        bad_redeem = await client.post(
            "/api/enrollment/v1/redeem",
            headers=owner_headers,
            json={"request_id": challenge["request_id"], "signature": _sign(key, challenge, "redeem")},
        )
        assert bad_redeem.status == 409
        assert any(
            r.levelno == logging.WARNING and "invalid state" in r.getMessage()
            for r in caplog.records
        )

        prove = await client.post(
            "/api/enrollment/v1/prove",
            headers=owner_headers,
            json={"request_id": challenge["request_id"], "signature": _sign(key, challenge, "prove")},
        )
        assert prove.status == 200
        code = (await prove.json())["code"]

        init = await client.post(
            "/api/enrollment/v1/initiate",
            headers=owner_headers,
            json={"request_id": challenge["request_id"], "code": code},
        )
        assert init.status == 200
        approve = await client.post(
            "/api/enrollment/v1/approve",
            headers=owner_headers,
            json={"request_id": challenge["request_id"], "code": code},
        )
        assert approve.status == 200

        caplog.clear()
        redeem = await client.post(
            "/api/enrollment/v1/redeem",
            headers=owner_headers,
            json={"request_id": challenge["request_id"], "signature": _sign(key, challenge, "redeem")},
        )
        assert redeem.status == 200
        dev_token = (await redeem.json())["device_token"]
        secrets_seen.append(dev_token)
        assert any(
            r.levelno == logging.INFO and f"browser device enrolled: {device_id}" in r.getMessage()
            for r in caplog.records
        )

        # Retire device via lifecycle revoke -> INFO milestone "device retired: dev_...".
        caplog.clear()
        revoke = await client.post(
            "/api/lifecycle/v1/revoke",
            headers=owner_headers,
            json={"operation_id": "2" * 32, "role": "device", "subject": device_id},
        )
        assert revoke.status == 200
        assert any(
            r.levelno == logging.INFO and f"device retired: {device_id}" in r.getMessage()
            for r in caplog.records
        )

        # Polling lifecycle with revoked device token (no owner cookie) -> 401 WARNING.
        client.session.cookie_jar.clear()
        caplog.clear()
        poll = await client.post(
            "/api/lifecycle/v1/poll",
            headers={**HEADERS, "Authorization": f"Bearer {dev_token}"},
            json={},
        )
        assert poll.status == 401
        assert any(
            r.levelno == logging.WARNING and "unauthorized or revoked" in r.getMessage()
            for r in caplog.records
        )

    for secret in secrets_seen:
        assert secret not in caplog.text


async def test_ws_auth_failure_warnings_and_zero_secret_leakage(
    isolated_env: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    revoked_dev_token = "vx_dev_revoked_canary_token_1234567890"
    active_dev_token = "vx_dev_active_canary_token_1234567890"
    unknown_agent_token = "vx_int_unknown_subj_canary_1234567890"
    revoked_agent_token = "vx_int_revoked_agent_canary_1234567890"

    _seed_credential(revoked_dev_token, Role.DEVICE, "dev_revoked", enabled=False)
    _seed_credential(active_dev_token, Role.DEVICE, "dev_active", enabled=True)
    _seed_credential(unknown_agent_token, Role.INTEGRATION, "agent-does-not-exist", enabled=True)
    _seed_credential(revoked_agent_token, Role.INTEGRATION, "agent-revoked", enabled=False)

    async with TestClient(TestServer(make_app())) as client:
        # Device WS: missing token
        caplog.clear()
        async with client.ws_connect("/device") as ws:
            await ws.send_json({"type": "hello", "device_id": "dev_active"})
            reply = await ws.receive_json(timeout=2)
            assert reply["code"] == "UNAUTHORIZED"
        assert any(
            r.levelno == logging.WARNING and "missing token" in r.getMessage()
            for r in caplog.records
        )

        # Device WS: revoked token
        caplog.clear()
        async with client.ws_connect("/device") as ws:
            await ws.send_json({"type": "hello", "device_id": "dev_revoked", "token": revoked_dev_token})
            reply = await ws.receive_json(timeout=2)
            assert reply["code"] == "UNAUTHORIZED"
        assert any(
            r.levelno == logging.WARNING and "revoked" in r.getMessage()
            for r in caplog.records
        )

        # Device WS: wrong role/scope (valid token for dev_active claiming dev_other)
        caplog.clear()
        async with client.ws_connect("/device") as ws:
            await ws.send_json({"type": "hello", "device_id": "dev_other", "token": active_dev_token})
            reply = await ws.receive_json(timeout=2)
            assert reply["code"] == "FORBIDDEN"
        assert any(
            r.levelno == logging.WARNING and "wrong role/scope" in r.getMessage()
            for r in caplog.records
        )

        # Agent WS: unknown subject
        caplog.clear()
        async with client.ws_connect("/agent", headers=HEADERS) as ws:
            await ws.send_json({"type": "agent.auth", "token": unknown_agent_token})
            reply = await ws.receive_json(timeout=2)
            assert reply["code"] == "FORBIDDEN"
        assert any(
            r.levelno == logging.WARNING and "unknown subject" in r.getMessage()
            for r in caplog.records
        )

        # Agent WS: wrong role/scope (device token on /agent)
        caplog.clear()
        async with client.ws_connect("/agent", headers=HEADERS) as ws:
            await ws.send_json({"type": "agent.auth", "token": active_dev_token})
            reply = await ws.receive_json(timeout=2)
            assert reply["code"] == "FORBIDDEN"
        assert any(
            r.levelno == logging.WARNING and "wrong role/scope" in r.getMessage()
            for r in caplog.records
        )

        # Agent WS: revoked integration token
        caplog.clear()
        async with client.ws_connect("/agent", headers=HEADERS) as ws:
            await ws.send_json({"type": "agent.auth", "token": revoked_agent_token})
            reply = await ws.receive_json(timeout=2)
            assert reply["code"] == "UNAUTHORIZED"
        assert any(
            r.levelno == logging.WARNING and "revoked" in r.getMessage()
            for r in caplog.records
        )

    for secret in (revoked_dev_token, active_dev_token, unknown_agent_token, revoked_agent_token):
        assert secret not in caplog.text


def test_log_level_config_trifecta_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_dir = tmp_path / "cfg"
    config_dir.mkdir()
    monkeypatch.setenv("VAUXR_CONFIG_DIR", str(config_dir))
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    cfg_mod.reset_config()

    # 1. Default -> info
    assert cfg_mod.load_config().log_level == "info"

    # 2. config.json -> warning
    write_json(config_dir / "config.json", {"server": {"log_level": "WARNING"}})
    assert cfg_mod.load_config().log_level == "warning"

    # 3. LOG_LEVEL env var overrides config.json
    monkeypatch.setenv("LOG_LEVEL", "ERROR")
    assert cfg_mod.load_config().log_level == "error"

    # 4. vauxr serve --log-level overrides LOG_LEVEL env var and config.json
    seen: list[str] = []

    def fake_server_main() -> None:
        seen.append(cfg_mod.get_config().log_level)

    with mock.patch("vauxr.server.main", side_effect=fake_server_main):
        rc = cli.run(["serve", "--config-dir", str(config_dir), "--log-level", "DEBUG"])
    assert rc == 0
    assert seen == ["debug"]


def test_up_log_level_persists_into_launchd_and_systemd_service_env(tmp_path: Path) -> None:
    # launchd backend
    home_mac = tmp_path / "mac"
    paths_mac = service.resolve_paths(env={}, home=home_mac)

    def mac_runner(cmd: object, _timeout: float) -> service.CommandResult:
        argv = list(cmd)  # type: ignore[arg-type]
        if argv[:2] == ["launchctl", "print"]:
            return service.CommandResult(0, "state = running\npid = 1234\n", "")
        return service.CommandResult(0, "", "")

    mgr_mac = service.ServiceManager(
        paths=paths_mac,
        backend="launchd",
        env={},
        home=home_mac,
        command=["/usr/bin/python3", "-m", "vauxr"],
        runner=mac_runner,
    )
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = cli._cmd_up(
            argparse.Namespace(timeout=1.0, log_level="debug"),
            manager=mgr_mac,
            probe=lambda _p: cli.HealthCheckResult(reachable=True, status_code=200),
        )
    assert rc == 0
    plist = plistlib.loads(service.launchd_plist_path(home_mac).read_bytes())
    assert plist["EnvironmentVariables"]["LOG_LEVEL"] == "debug"

    # systemd backend (via cli.run parsing case-insensitive --log-level WARNING)
    home_lin = tmp_path / "linux"
    paths_lin = service.resolve_paths(env={}, home=home_lin)

    def lin_runner(cmd: object, _timeout: float) -> service.CommandResult:
        argv = list(cmd)  # type: ignore[arg-type]
        if argv[:3] == ["systemctl", "--user", "show"]:
            return service.CommandResult(0, "ActiveState=active\nMainPID=5678\n", "")
        return service.CommandResult(0, "", "")

    mgr_lin = service.ServiceManager(
        paths=paths_lin,
        backend="systemd",
        env={"LOG_LEVEL": "info"},
        home=home_lin,
        command=["/usr/bin/python3", "-m", "vauxr"],
        runner=lin_runner,
    )
    with (
        contextlib.redirect_stdout(io.StringIO()),
        mock.patch.object(cli, "probe_loopback_http", return_value=cli.HealthCheckResult(True, 200)),
        mock.patch.object(cli, "is_linger_enabled", return_value=True),
    ):
        rc = cli.run(["up", "--timeout", "1", "--log-level", "WARNING"], manager=mgr_lin)
    assert rc == 0
    unit_text = service.systemd_unit_path(env={}, home=home_lin).read_text(encoding="utf-8")
    assert 'Environment="LOG_LEVEL=warning"' in unit_text


def test_logs_level_filter_static_and_follow_file_and_systemd(tmp_path: Path) -> None:
    paths = service.resolve_paths(env={"XDG_STATE_HOME": str(tmp_path / "state")}, home=tmp_path)
    paths.log_file.parent.mkdir(parents=True, exist_ok=True)
    paths.log_file.write_text(
        "DEBUG:vauxr.owner:verbose detail\n"
        "INFO:vauxr.server:listening on ws=8765, http=8080\n"
        "WARNING:vauxr.owner:owner login rejected: invalid operator token\n"
        "ERROR:vauxr.server:failed to connect\n"
        "  Traceback detail line\n"
        "CRITICAL:vauxr.server:fatal error\n",
        encoding="utf-8",
    )

    mgr = service.ServiceManager(paths=paths, backend="daemon", env={}, home=tmp_path)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = cli.run(["logs", "-n", "10", "--level", "WARNING"], manager=mgr)
    assert rc == 0
    text = out.getvalue()
    assert "DEBUG:" not in text
    assert "INFO:" not in text
    assert "WARNING:vauxr.owner:owner login rejected" in text
    assert "ERROR:vauxr.server:failed to connect" in text
    assert "  Traceback detail line" in text
    assert "CRITICAL:vauxr.server:fatal error" in text

    # Follow mode on file backend: append an INFO line (filtered out) and an ERROR line (emitted).
    follow_out = io.StringIO()
    calls = {"n": 0}

    def stop_after_append(_delay: float) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            with paths.log_file.open("a", encoding="utf-8") as fh:
                fh.write("INFO:vauxr.server:ignored live info\n")
                fh.write("ERROR:vauxr.server:live error event\n")
        else:
            raise KeyboardInterrupt

    with mock.patch("vauxr.service.time.sleep", side_effect=stop_after_append):
        rc = mgr.read_logs(lines=1, follow=True, level="error", stream=follow_out)
    assert rc == 0
    assert "ignored live info" not in follow_out.getvalue()
    assert "CRITICAL:vauxr.server:fatal error" in follow_out.getvalue()
    assert "ERROR:vauxr.server:live error event" in follow_out.getvalue()

    # Systemd journalctl backend with --level warning (both static and follow).
    journal_lines = (
        "Dec 13 11:02:01 host python3[10]: INFO:vauxr.server:listening\n"
        "Dec 13 11:02:02 host python3[10]: WARNING:vauxr.owner:owner claim rejected\n"
        "Dec 13 11:02:03 host python3[10]: ERROR:vauxr.server:boom\n"
    )
    fake_proc = mock.MagicMock()
    fake_proc.stdout = io.StringIO(journal_lines)
    fake_proc.wait.return_value = 0

    mgr_sys = service.ServiceManager(paths=paths, backend="systemd", env={}, home=tmp_path)
    sys_out = io.StringIO()
    with mock.patch("vauxr.service.subprocess.Popen", return_value=fake_proc) as popen_mock:
        rc = mgr_sys.read_logs(lines=5, follow=False, level="warning", stream=sys_out)
    assert rc == 0
    assert "INFO:" not in sys_out.getvalue()
    assert "WARNING:vauxr.owner:owner claim rejected" in sys_out.getvalue()
    assert "ERROR:vauxr.server:boom" in sys_out.getvalue()
    assert popen_mock.call_args.args[0][:4] == ["journalctl", "--user", "-u", "vauxr.service"]

    fake_proc_follow = mock.MagicMock()
    fake_proc_follow.stdout = io.StringIO(journal_lines)
    fake_proc_follow.wait.return_value = 0
    sys_follow_out = io.StringIO()
    with mock.patch("vauxr.service.subprocess.Popen", return_value=fake_proc_follow) as popen_follow:
        rc = mgr_sys.read_logs(lines=5, follow=True, level="error", stream=sys_follow_out)
    assert rc == 0
    assert "WARNING:" not in sys_follow_out.getvalue()
    assert "ERROR:vauxr.server:boom" in sys_follow_out.getvalue()
    assert "--follow" in popen_follow.call_args.args[0]


def test_parse_log_line_level_and_logs_filter_with_timestamps_and_legacy(tmp_path: Path) -> None:
    assert service.parse_log_line_level("2026-12-13 12:34:56 DEBUG:vauxr.http:200 agents listed: 1") == 10
    assert service.parse_log_line_level("2026-12-13 12:34:56 INFO:vauxr.server:listening") == 20
    assert service.parse_log_line_level("2026-12-13 12:34:56 WARNING:vauxr.owner:rejected") == 30
    assert service.parse_log_line_level("2026-12-13 12:34:56 ERROR:vauxr.server:failed") == 40
    assert service.parse_log_line_level("2026-12-13 12:34:56 CRITICAL:vauxr.server:fatal") == 50
    assert service.parse_log_line_level("INFO:vauxr.server:legacy line") == 20
    assert service.parse_log_line_level("Dec 13 11:02:01 host python3[10]: 2026-12-13 12:34:56 WARNING:vauxr.owner:warn") == 30
    assert service.parse_log_line_level("Dec 13 11:02:01 host python3[10]: ERROR:vauxr.server:err") == 40
    assert service.parse_log_line_level("  continuation traceback line") is None

    paths = service.resolve_paths(env={"XDG_STATE_HOME": str(tmp_path / "state")}, home=tmp_path)
    paths.log_file.parent.mkdir(parents=True, exist_ok=True)
    paths.log_file.write_text(
        "INFO:vauxr.server:legacy info\n"
        "2026-12-13 12:34:56 INFO:vauxr.server:timestamped info\n"
        "WARNING:vauxr.owner:legacy warn\n"
        "2026-12-13 12:34:57 WARNING:vauxr.owner:timestamped warn\n"
        "2026-12-13 12:34:58 ERROR:vauxr.server:timestamped error\n"
        "  traceback detail\n",
        encoding="utf-8",
    )
    mgr = service.ServiceManager(paths=paths, backend="daemon", env={}, home=tmp_path)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = cli.run(["logs", "-n", "20", "--level", "WARNING"], manager=mgr)
    assert rc == 0
    text = out.getvalue()
    assert "legacy info" not in text
    assert "timestamped info" not in text
    assert "legacy warn" in text
    assert "timestamped warn" in text
    assert "timestamped error" in text
    assert "  traceback detail" in text


def test_server_main_configures_timestamped_logging(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import vauxr.server as server_mod

    basic_calls: list[dict[str, object]] = []

    def fake_basic_config(**kwargs: object) -> None:
        basic_calls.append(kwargs)

    monkeypatch.setattr(logging, "basicConfig", fake_basic_config)
    monkeypatch.setattr(asyncio, "run", lambda coro: coro.close())
    server_mod.main()
    assert len(basic_calls) == 1
    assert basic_calls[0]["format"] == "%(asctime)s %(levelname)s:%(name)s:%(message)s"
    assert basic_calls[0]["datefmt"] == "%Y-%m-%d %H:%M:%S"


async def test_run_server_passes_reuse_address_true(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import vauxr.server as server_mod

    site_kwargs: list[dict[str, object]] = []

    class FakeSite:
        def __init__(self, _runner: object, **kwargs: object) -> None:
            site_kwargs.append(kwargs)

        async def start(self) -> None:
            return None

    class FakeEvent:
        async def wait(self) -> None:
            return None

    monkeypatch.setattr(server_mod.web, "TCPSite", FakeSite)
    monkeypatch.setattr(asyncio, "Event", FakeEvent)
    await server_mod.run_server(make_app())
    assert len(site_kwargs) >= 2
    assert all(kw.get("reuse_address") is True for kw in site_kwargs)
