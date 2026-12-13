"""Unit tests for the Vauxr CLI lifecycle, 3-tier service manager, and _web_dist fallback."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import plistlib
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vauxr import cli, service, update_check


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class TestPathResolution(unittest.TestCase):
    def test_default_xdg_paths(self) -> None:
        home = Path("/tmp/test-home")
        paths = service.resolve_paths(env={}, home=home)
        self.assertEqual(paths.config_file, home / ".config" / "vauxr" / "config.json")
        self.assertEqual(paths.config_dir, home / ".config" / "vauxr")
        self.assertEqual(paths.data_dir, home / ".local" / "share" / "vauxr" / "data")
        self.assertEqual(paths.state_dir, home / ".local" / "state" / "vauxr")
        self.assertEqual(paths.pid_file, home / ".local" / "state" / "vauxr" / "vauxr.pid")
        self.assertEqual(paths.log_file, home / ".local" / "state" / "vauxr" / "vauxr.log")

    def test_xdg_and_vauxr_env_overrides(self) -> None:
        env = {
            "XDG_CONFIG_HOME": "/custom/cfg",
            "XDG_DATA_HOME": "/custom/data",
            "XDG_STATE_HOME": "/custom/state",
        }
        paths = service.resolve_paths(env=env, home=Path("/ignored"))
        self.assertEqual(paths.config_file, Path("/custom/cfg/vauxr/config.json"))
        self.assertEqual(paths.data_dir, Path("/custom/data/vauxr/data"))
        self.assertEqual(paths.state_dir, Path("/custom/state/vauxr"))

        override_env = {
            "VAUXR_CONFIG_FILE": "/etc/vauxr/prod.json",
            "VAUXR_CONFIG_DIR": "/ignored/dir",
            "VAUXR_DATA_DIR": "/var/lib/vauxr",
            "XDG_STATE_HOME": "/var/state",
        }
        paths2 = service.resolve_paths(env=override_env, home=Path("/ignored"))
        self.assertEqual(paths2.config_file, Path("/etc/vauxr/prod.json"))
        self.assertEqual(paths2.config_dir, Path("/etc/vauxr"))
        self.assertEqual(paths2.data_dir, Path("/var/lib/vauxr"))
        self.assertEqual(paths2.pid_file, Path("/var/state/vauxr/vauxr.pid"))


class TestBackendDetectionAndRendering(unittest.TestCase):
    def test_detect_backend_tiers(self) -> None:
        self.assertEqual(
            service.detect_backend(platform="darwin", env={}),
            "launchd",
        )
        ok_runner = lambda _cmd, _t: service.CommandResult(0, "PATH=/usr/bin\n", "")
        fail_runner = lambda _cmd, _t: service.CommandResult(1, "", "Failed to connect to bus")
        self.assertEqual(
            service.detect_backend(
                platform="linux",
                env={},
                runner=ok_runner,
                which=lambda name: "/usr/bin/systemctl" if name == "systemctl" else None,
            ),
            "systemd",
        )
        self.assertEqual(
            service.detect_backend(
                platform="linux",
                env={},
                runner=fail_runner,
                which=lambda name: "/usr/bin/systemctl" if name == "systemctl" else None,
            ),
            "daemon",
        )
        self.assertEqual(
            service.detect_backend(
                platform="linux",
                env={},
                runner=ok_runner,
                which=lambda _name: None,
            ),
            "daemon",
        )
        self.assertEqual(
            service.detect_backend(platform="darwin", env={"VAUXR_SERVICE_BACKEND": "daemon"}),
            "daemon",
        )

    def test_launchd_plist_and_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            paths = service.resolve_paths(env={}, home=home)
            commands: list[list[str]] = []

            def fake_runner(cmd: object, _timeout: float) -> service.CommandResult:
                argv = list(cmd)  # type: ignore[arg-type]
                commands.append(argv)
                if argv[:2] == ["launchctl", "print"]:
                    return service.CommandResult(0, "state = running\npid = 4242\n", "")
                return service.CommandResult(0, "", "")

            mgr = service.ServiceManager(
                paths=paths,
                backend="launchd",
                env={},
                home=home,
                command=["/usr/local/bin/python3.12", "-m", "vauxr"],
                runner=fake_runner,
            )
            status = mgr.start()
            self.assertTrue(status.running)
            self.assertEqual(status.backend, "launchd")
            self.assertEqual(status.pid, 4242)

            plist_file = service.launchd_plist_path(home)
            self.assertTrue(plist_file.is_file())
            parsed = plistlib.loads(plist_file.read_bytes())
            self.assertEqual(parsed["Label"], service.LAUNCHD_LABEL)
            self.assertEqual(parsed["ProgramArguments"], ["/usr/local/bin/python3.12", "-m", "vauxr"])
            self.assertEqual(parsed["StandardOutPath"], str(paths.log_file))
            self.assertEqual(parsed["StandardErrorPath"], str(paths.log_file))
            self.assertTrue(parsed["RunAtLoad"])
            self.assertTrue(parsed["KeepAlive"])
            self.assertEqual(parsed["EnvironmentVariables"]["VAUXR_DATA_DIR"], str(paths.data_dir))
            self.assertTrue(any(c[:2] == ["launchctl", "bootstrap"] for c in commands))
            self.assertFalse(any(c[:2] == ["launchctl", "kickstart"] for c in commands))

            was_running = mgr.stop()
            self.assertTrue(was_running)
            self.assertTrue(any(c[:2] == ["launchctl", "bootout"] for c in commands))

    def test_systemd_unit_lifecycle_and_linger_hint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            paths = service.resolve_paths(env={}, home=home)
            commands: list[list[str]] = []
            running_flag = {"active": False}

            def fake_runner(cmd: object, _timeout: float) -> service.CommandResult:
                argv = list(cmd)  # type: ignore[arg-type]
                commands.append(argv)
                if argv[:3] == ["systemctl", "--user", "restart"]:
                    running_flag["active"] = True
                elif argv[:3] == ["systemctl", "--user", "stop"]:
                    running_flag["active"] = False
                elif argv[:3] == ["systemctl", "--user", "show"]:
                    if running_flag["active"]:
                        return service.CommandResult(0, "ActiveState=active\nMainPID=7777\n", "")
                    return service.CommandResult(0, "ActiveState=inactive\nMainPID=0\n", "")
                return service.CommandResult(0, "", "")

            mgr = service.ServiceManager(
                paths=paths,
                backend="systemd",
                env={},
                home=home,
                command=["/usr/bin/python3.12", "-m", "vauxr"],
                runner=fake_runner,
            )

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli._cmd_up(
                    argparse.Namespace(timeout=1.0),
                    manager=mgr,
                    probe=lambda _port: cli.HealthCheckResult(reachable=True, status_code=200),
                    linger_check=lambda: False,
                )
            self.assertEqual(rc, 0)
            output = buf.getvalue()
            self.assertIn("Portal: http://localhost:8080", output)
            self.assertIn("loginctl enable-linger", output)

            unit_file = service.systemd_unit_path(env={}, home=home)
            self.assertTrue(unit_file.is_file())
            unit_text = unit_file.read_text(encoding="utf-8")
            self.assertIn("[Unit]", unit_text)
            self.assertIn("ExecStart=", unit_text)
            self.assertIn("VAUXR_DATA_DIR=", unit_text)
            self.assertTrue(any(c[:3] == ["systemctl", "--user", "daemon-reload"] for c in commands))
            self.assertTrue(any(c[:3] == ["systemctl", "--user", "enable"] for c in commands))

            # Linger detection helper checks linger_dir directly.
            linger_dir = home / "linger"
            linger_dir.mkdir()
            self.assertFalse(
                service.is_linger_enabled(
                    "alice",
                    linger_dir=linger_dir,
                    which=lambda _name: None,
                )
            )
            (linger_dir / "alice").write_text("", encoding="utf-8")
            self.assertTrue(
                service.is_linger_enabled(
                    "alice",
                    linger_dir=linger_dir,
                    which=lambda _name: None,
                )
            )

            self.assertTrue(mgr.stop())
            self.assertFalse(mgr.status().running)


class TestDaemonLifecycleAndCLI(unittest.TestCase):
    def test_real_daemon_up_status_logs_down_and_stale_pid(self) -> None:
        port = _free_port()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = {
                "XDG_CONFIG_HOME": str(root / "config"),
                "XDG_DATA_HOME": str(root / "data"),
                "XDG_STATE_HOME": str(root / "state"),
                "HTTP_PORT": str(port),
            }
            paths = service.resolve_paths(env=env, home=root)

            # Tiny stdlib HTTP server that logs startup and exits cleanly on SIGTERM.
            dummy_server = (
                "import http.server, signal, sys; "
                "signal.signal(signal.SIGTERM, lambda *_: sys.exit(0)); "
                "print('dummy vauxr listening on loopback', flush=True); "
                f"srv = http.server.HTTPServer(('127.0.0.1', {port}), http.server.BaseHTTPRequestHandler); "
                "srv.serve_forever()"
            )
            mgr = service.ServiceManager(
                paths=paths,
                backend="daemon",
                env=env,
                home=root,
                command=[sys.executable, "-c", dummy_server],
            )

            # Seed local devices.json and agents.json to verify zero-auth status inspection.
            paths.data_dir.mkdir(parents=True, exist_ok=True)
            (paths.data_dir / "devices.json").write_text(
                json.dumps({"dev-1": {"name": "Kitchen"}, "dev-2": {"name": "Desk"}}),
                encoding="utf-8",
            )
            (paths.data_dir / "agents.json").write_text(
                json.dumps({
                    "version": 1,
                    "agents": [
                        {
                            "id": "vauxr-support",
                            "name": "Default Support",
                            "type": "langchain",
                            "createdAt": "2026-01-01T00:00:00+00:00",
                        }
                    ],
                    "active_agent": "vauxr-support",
                }),
                encoding="utf-8",
            )

            try:
                up_buf = io.StringIO()
                with contextlib.redirect_stdout(up_buf):
                    rc = cli.run(["up", "--timeout", "5"], manager=mgr)
                self.assertEqual(rc, 0)
                self.assertTrue(paths.config_file.is_file())
                self.assertTrue(paths.pid_file.is_file())
                self.assertIn(f"Portal: http://localhost:{port}", up_buf.getvalue())

                status_buf = io.StringIO()
                with contextlib.redirect_stdout(status_buf):
                    rc = cli.run(["status", "--json"], manager=mgr)
                self.assertEqual(rc, 0)
                payload = json.loads(status_buf.getvalue())
                self.assertEqual(payload["service"]["state"], "running")
                self.assertEqual(payload["service"]["backend"], "daemon")
                self.assertIsInstance(payload["service"]["pid"], int)
                self.assertTrue(payload["http_health"]["reachable"])
                self.assertEqual(payload["devices"]["registered"], 2)
                self.assertEqual(payload["active_agent"]["id"], "vauxr-support")
                self.assertEqual(payload["active_agent"]["name"], "Default Support")

                text_status = io.StringIO()
                with contextlib.redirect_stdout(text_status):
                    rc = cli.run(["status"], manager=mgr)
                self.assertEqual(rc, 0)
                self.assertIn("Devices: 2 registered", text_status.getvalue())
                self.assertIn("Default Support (vauxr-support)", text_status.getvalue())

                logs_buf = io.StringIO()
                with contextlib.redirect_stdout(logs_buf):
                    rc = cli.run(["logs", "-n", "10"], manager=mgr)
                self.assertEqual(rc, 0)
                self.assertIn("dummy vauxr listening", logs_buf.getvalue())

                down_buf = io.StringIO()
                with contextlib.redirect_stdout(down_buf):
                    rc = cli.run(["down"], manager=mgr)
                self.assertEqual(rc, 0)
                self.assertIn("Vauxr stopped (daemon).", down_buf.getvalue())
                self.assertFalse(paths.pid_file.exists())
                self.assertFalse(mgr.status().running)
            finally:
                mgr.stop(timeout=2.0)

            # Stale PID detection cleans up dead/corrupt PID files.
            paths.state_dir.mkdir(parents=True, exist_ok=True)
            paths.pid_file.write_text("999999\n", encoding="utf-8")
            stale_status = mgr.status()
            self.assertFalse(stale_status.running)
            self.assertFalse(paths.pid_file.exists())

            paths.pid_file.write_text("not-a-pid\n", encoding="utf-8")
            self.assertFalse(mgr.status().running)
            self.assertFalse(paths.pid_file.exists())

    def test_bare_cli_prints_help(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli.run([])
        self.assertEqual(rc, 0)
        text = buf.getvalue()
        for cmd in ("serve", "up", "down", "status", "logs", "update", "owner"):
            self.assertIn(cmd, text)

    def test_detect_update_command_variants(self) -> None:
        self.assertEqual(
            cli.detect_update_command(
                None,
                executable="/home/u/.local/pipx/venvs/vauxr/bin/python",
                which=lambda name: "/usr/bin/pipx" if name == "pipx" else None,
            ),
            ["pipx", "upgrade", "vauxr"],
        )
        self.assertEqual(
            cli.detect_update_command(
                "/tmp/vauxr-2.0.whl",
                executable="/home/u/.local/share/uv/tools/vauxr/bin/python",
                which=lambda name: "/usr/bin/uv" if name == "uv" else None,
            ),
            ["uv", "tool", "install", "--upgrade", "/tmp/vauxr-2.0.whl"],
        )
        self.assertEqual(
            cli.detect_update_command(
                None,
                executable="/opt/venv/bin/python",
                which=lambda name: "/usr/bin/uv" if name == "uv" else None,
                has_pip=False,
            ),
            ["uv", "pip", "install", "--python", "/opt/venv/bin/python", "--upgrade", "vauxr"],
        )
        self.assertEqual(
            cli.detect_update_command(
                "vauxr==2.0.0",
                executable="/opt/venv/bin/python",
                which=lambda _name: None,
                has_pip=True,
            ),
            ["/opt/venv/bin/python", "-m", "pip", "install", "--upgrade", "vauxr==2.0.0"],
        )

    def test_update_restarts_only_when_previously_running(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = service.resolve_paths(env={}, home=root)
            mgr = mock.MagicMock(spec=service.ServiceManager)
            mgr.paths = paths
            mgr.env = {}
            mgr.status.return_value = service.ServiceStatus(running=True, backend="daemon", pid=123)

            ran_cmds: list[list[str]] = []
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli._cmd_update(
                    argparse.Namespace(spec="/tmp/vauxr.whl"),
                    manager=mgr,
                    run_upgrade=lambda cmd: (ran_cmds.append(list(cmd)), 0)[1],
                    probe=lambda _port: cli.HealthCheckResult(reachable=True, status_code=200),
                )
            self.assertEqual(rc, 0)
            self.assertEqual(len(ran_cmds), 1)
            mgr.stop.assert_called_once()
            mgr.start.assert_called_once()

            mgr.reset_mock()
            mgr.status.return_value = service.ServiceStatus(running=False, backend="daemon", pid=None)
            with contextlib.redirect_stdout(io.StringIO()):
                rc = cli._cmd_update(
                    argparse.Namespace(spec=None),
                    manager=mgr,
                    run_upgrade=lambda _cmd: 0,
                )
            self.assertEqual(rc, 0)
            mgr.stop.assert_not_called()
            mgr.start.assert_not_called()


class TestStaticPortalFallback(unittest.TestCase):
    def test_resolve_web_dist_prefers_local_then_packaged(self) -> None:
        try:
            import vauxr.web.server as web_server
        except ImportError:
            self.skipTest("aiohttp not installed in this Python environment")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            local_dist = root / "web-client" / "dist"
            packaged_dist = root / "site-packages" / "vauxr" / "_web_dist"
            packaged_dist.mkdir(parents=True)
            (packaged_dist / "index.html").write_text("<html>packaged</html>", encoding="utf-8")

            prev_cwd = os.getcwd()
            try:
                os.chdir(root)
                with mock.patch.object(web_server, "PACKAGED_WEB_DIST", str(packaged_dist)):
                    # Local ./web-client/dist absent -> falls back to packaged _web_dist.
                    self.assertEqual(web_server.resolve_web_dist_dir(), str(packaged_dist))

                    # Local ./web-client/dist present -> preferred over packaged _web_dist.
                    local_dist.mkdir(parents=True)
                    (local_dist / "index.html").write_text("<html>local</html>", encoding="utf-8")
                    self.assertEqual(web_server.resolve_web_dist_dir(), str(local_dist))

                # Neither present -> returns None.
                with (
                    mock.patch.object(web_server, "PACKAGED_WEB_DIST", str(root / "missing")),
                    mock.patch.object(web_server, "WEB_CLIENT_DIST", "nonexistent/dist"),
                ):
                    self.assertIsNone(web_server.resolve_web_dist_dir())
            finally:
                os.chdir(prev_cwd)


class _FakeTTY(io.StringIO):
    def isatty(self) -> bool:
        return True


class TestAnsiColorGating(unittest.TestCase):
    def test_colors_enabled_honors_no_color_force_color_and_tty(self) -> None:
        non_tty = io.StringIO()
        tty = _FakeTTY()

        self.assertFalse(cli.colors_enabled(stream=non_tty, env={}))
        self.assertTrue(cli.colors_enabled(stream=tty, env={}))
        self.assertTrue(cli.colors_enabled(stream=non_tty, env={"FORCE_COLOR": "1"}))
        self.assertFalse(cli.colors_enabled(stream=tty, env={"FORCE_COLOR": "0"}))
        self.assertFalse(cli.colors_enabled(stream=tty, env={"NO_COLOR": "1"}))
        self.assertFalse(cli.colors_enabled(stream=tty, env={"NO_COLOR": "1", "FORCE_COLOR": "1"}))

    def test_status_json_never_emits_ansi_even_with_force_color(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = service.resolve_paths(env={}, home=root)
            mgr = mock.MagicMock(spec=service.ServiceManager)
            mgr.paths = paths
            mgr.env = {}
            mgr.status.return_value = service.ServiceStatus(running=False, backend="daemon", pid=None)

            json_buf = io.StringIO()
            with mock.patch.dict(os.environ, {"FORCE_COLOR": "1"}, clear=False):
                os.environ.pop("NO_COLOR", None)
                with contextlib.redirect_stdout(json_buf):
                    rc = cli._cmd_status(
                        argparse.Namespace(json=True),
                        manager=mgr,
                        probe=lambda _p: cli.HealthCheckResult(reachable=False, error="refused"),
                    )
            self.assertEqual(rc, 0)
            raw_json = json_buf.getvalue()
            self.assertNotIn("\033[", raw_json)
            parsed = json.loads(raw_json)
            self.assertEqual(parsed["service"]["state"], "stopped")

            # Text status emits ANSI when FORCE_COLOR=1 and strips it when NO_COLOR=1.
            color_buf = io.StringIO()
            with mock.patch.dict(os.environ, {"FORCE_COLOR": "1"}, clear=False):
                os.environ.pop("NO_COLOR", None)
                with contextlib.redirect_stdout(color_buf):
                    cli._cmd_status(
                        argparse.Namespace(json=False),
                        manager=mgr,
                        probe=lambda _p: cli.HealthCheckResult(reachable=False, error="refused"),
                    )
            self.assertIn("\033[", color_buf.getvalue())

            plain_buf = io.StringIO()
            with (
                mock.patch.dict(os.environ, {"NO_COLOR": "1", "FORCE_COLOR": "1"}, clear=False),
                contextlib.redirect_stdout(plain_buf),
            ):
                cli._cmd_status(
                    argparse.Namespace(json=False),
                    manager=mgr,
                    probe=lambda _p: cli.HealthCheckResult(reachable=False, error="refused"),
                )
            self.assertNotIn("\033[", plain_buf.getvalue())

    def test_logo_renders_only_when_color_enabled_and_omitted_otherwise(self) -> None:
        marker = cli.LOGO_LINES[0].strip()

        # Bare vauxr with FORCE_COLOR=1 renders the logo.
        color_help = io.StringIO()
        with mock.patch.dict(os.environ, {"FORCE_COLOR": "1"}, clear=False):
            os.environ.pop("NO_COLOR", None)
            with contextlib.redirect_stdout(color_help):
                rc = cli.run([])
        self.assertEqual(rc, 0)
        self.assertIn(marker, color_help.getvalue())

        # Bare vauxr on non-TTY without FORCE_COLOR omits the logo.
        plain_help = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FORCE_COLOR", None)
            os.environ.pop("NO_COLOR", None)
            with contextlib.redirect_stdout(plain_help):
                rc = cli.run([])
        self.assertEqual(rc, 0)
        self.assertNotIn(marker, plain_help.getvalue())

        # Bare vauxr with NO_COLOR=1 + FORCE_COLOR=1 omits the logo.
        no_color_help = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"NO_COLOR": "1", "FORCE_COLOR": "1"}, clear=False),
            contextlib.redirect_stdout(no_color_help),
        ):
            rc = cli.run([])
        self.assertEqual(rc, 0)
        self.assertNotIn(marker, no_color_help.getvalue())

        # vauxr up renders logo with FORCE_COLOR=1 and omits it with NO_COLOR=1.
        with tempfile.TemporaryDirectory() as tmp:
            paths = service.resolve_paths(env={}, home=Path(tmp))
            mgr = mock.MagicMock(spec=service.ServiceManager)
            mgr.paths = paths
            mgr.env = {}
            mgr.backend = "daemon"
            mgr.start.return_value = service.ServiceStatus(running=True, backend="daemon", pid=111)
            mgr.status.return_value = service.ServiceStatus(running=True, backend="daemon", pid=111)

            up_color = io.StringIO()
            with mock.patch.dict(os.environ, {"FORCE_COLOR": "1"}, clear=False):
                os.environ.pop("NO_COLOR", None)
                with contextlib.redirect_stdout(up_color):
                    cli._cmd_up(
                        argparse.Namespace(timeout=1.0),
                        manager=mgr,
                        probe=lambda _p: cli.HealthCheckResult(reachable=True, status_code=200),
                    )
            self.assertIn(marker, up_color.getvalue())

            up_plain = io.StringIO()
            with (
                mock.patch.dict(os.environ, {"NO_COLOR": "1", "FORCE_COLOR": "1"}, clear=False),
                contextlib.redirect_stdout(up_plain),
            ):
                cli._cmd_up(
                    argparse.Namespace(timeout=1.0),
                    manager=mgr,
                    probe=lambda _p: cli.HealthCheckResult(reachable=True, status_code=200),
                )
            self.assertNotIn(marker, up_plain.getvalue())

    def test_bare_owner_and_owner_help_exit_zero_and_honor_no_color(self) -> None:
        try:
            import vauxr.auth.cli  # noqa: F401
        except ImportError:
            self.skipTest("owner auth dependencies not installed in this Python environment")

        # Bare vauxr owner on non-TTY prints clean help with zero ANSI codes and exits 0.
        plain_owner = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FORCE_COLOR", None)
            os.environ.pop("NO_COLOR", None)
            with contextlib.redirect_stdout(plain_owner):
                rc = cli.run(["owner"])
        self.assertEqual(rc, 0)
        out = plain_owner.getvalue()
        for cmd in ("generate-token", "claim", "recover"):
            self.assertIn(cmd, out)
        self.assertNotIn("\033[", out)

        # vauxr owner --help with NO_COLOR=1 exits 0 with zero ANSI codes.
        help_owner = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"NO_COLOR": "1", "FORCE_COLOR": "1"}, clear=False),
            contextlib.redirect_stdout(help_owner),
            self.assertRaises(SystemExit) as exc,
        ):
            cli.run(["owner", "--help"])
        self.assertEqual(exc.exception.code, 0)
        help_out = help_owner.getvalue()
        for cmd in ("generate-token", "claim", "recover"):
            self.assertIn(cmd, help_out)
        self.assertNotIn("\033[", help_out)

        # Bare vauxr owner with FORCE_COLOR=1 emits ANSI styling + logo.
        color_owner = io.StringIO()
        with mock.patch.dict(os.environ, {"FORCE_COLOR": "1"}, clear=False):
            os.environ.pop("NO_COLOR", None)
            with contextlib.redirect_stdout(color_owner):
                rc = cli.run(["owner"])
        self.assertEqual(rc, 0)
        self.assertIn("\033[", color_owner.getvalue())
        self.assertIn(cli.LOGO_LINES[0], color_owner.getvalue())


class TestOwnerCommandPathResolution(unittest.TestCase):
    def test_apply_service_path_defaults_preserves_explicit_overrides(self) -> None:
        home = Path("/tmp/owner-home")

        empty_env: dict[str, str] = {}
        paths = service.apply_service_path_defaults(empty_env, home=home)
        self.assertEqual(empty_env["VAUXR_DATA_DIR"], str(home / ".local" / "share" / "vauxr" / "data"))
        self.assertEqual(empty_env["VAUXR_CONFIG_DIR"], str(home / ".config" / "vauxr"))
        self.assertNotIn("VAUXR_CONFIG_FILE", empty_env)
        self.assertEqual(paths.data_dir, home / ".local" / "share" / "vauxr" / "data")

        explicit_dirs = {
            "VAUXR_DATA_DIR": "/var/lib/vauxr",
            "VAUXR_CONFIG_DIR": "/etc/vauxr",
        }
        service.apply_service_path_defaults(explicit_dirs, home=home)
        self.assertEqual(explicit_dirs["VAUXR_DATA_DIR"], "/var/lib/vauxr")
        self.assertEqual(explicit_dirs["VAUXR_CONFIG_DIR"], "/etc/vauxr")
        self.assertNotIn("VAUXR_CONFIG_FILE", explicit_dirs)

        explicit_file = {
            "VAUXR_CONFIG_FILE": "/etc/vauxr/custom.json",
        }
        service.apply_service_path_defaults(explicit_file, home=home)
        self.assertEqual(explicit_file["VAUXR_CONFIG_FILE"], "/etc/vauxr/custom.json")
        self.assertNotIn("VAUXR_CONFIG_DIR", explicit_file)
        self.assertEqual(explicit_file["VAUXR_DATA_DIR"], str(home / ".local" / "share" / "vauxr" / "data"))

    def test_owner_claim_uses_service_paths_from_unrelated_cwd(self) -> None:
        try:
            import vauxr.auth.cli  # noqa: F401
        except ImportError:
            self.skipTest("owner auth dependencies not installed in this Python environment")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            unrelated_cwd = root / "unrelated-cwd"
            home.mkdir()
            unrelated_cwd.mkdir()

            cfg_dir = home / ".config" / "vauxr"
            cfg_dir.mkdir(parents=True)
            (cfg_dir / "config.json").write_text(
                json.dumps({"owner": {"origin": "http://192.0.2.10:8080"}}),
                encoding="utf-8",
            )
            expected_authz = home / ".local" / "share" / "vauxr" / "data" / "authz.json"

            clean_env = {
                "HOME": str(home),
                "NO_COLOR": "1",
            }
            fake_in = _FakeTTY()
            fake_out = _FakeTTY()
            prev_cwd = os.getcwd()
            try:
                os.chdir(unrelated_cwd)
                with (
                    mock.patch.dict(os.environ, clean_env, clear=True),
                    mock.patch.object(sys, "stdin", fake_in),
                    mock.patch.object(sys, "stdout", fake_out),
                ):
                    rc = cli.run(["owner", "claim"])
            finally:
                os.chdir(prev_cwd)

            self.assertEqual(rc, 0)
            self.assertTrue(expected_authz.is_file())
            self.assertFalse((unrelated_cwd / "data" / "authz.json").exists())
            self.assertFalse((unrelated_cwd / "data").exists())
            output = fake_out.getvalue()
            self.assertIn("http://192.0.2.10:8080", output)
            lines = [line.strip() for line in output.splitlines() if line.strip()]
            self.assertGreaterEqual(len(lines), 3)
            self.assertGreaterEqual(len(lines[-1]), 20)

    def test_owner_claim_preserves_explicit_vauxr_env_overrides(self) -> None:
        try:
            import vauxr.auth.cli  # noqa: F401
        except ImportError:
            self.skipTest("owner auth dependencies not installed in this Python environment")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            unrelated_cwd = root / "unrelated-cwd"
            explicit_data = root / "custom-data"
            explicit_cfg_file = root / "custom-cfg" / "prod.json"
            home.mkdir()
            unrelated_cwd.mkdir()
            explicit_cfg_file.parent.mkdir(parents=True)
            explicit_cfg_file.write_text(
                json.dumps({"owner": {"origin": "http://192.0.2.20:8080"}}),
                encoding="utf-8",
            )

            env = {
                "HOME": str(home),
                "NO_COLOR": "1",
                "VAUXR_DATA_DIR": str(explicit_data),
                "VAUXR_CONFIG_FILE": str(explicit_cfg_file),
            }
            fake_in = _FakeTTY()
            fake_out = _FakeTTY()
            prev_cwd = os.getcwd()
            try:
                os.chdir(unrelated_cwd)
                with (
                    mock.patch.dict(os.environ, env, clear=True),
                    mock.patch.object(sys, "stdin", fake_in),
                    mock.patch.object(sys, "stdout", fake_out),
                ):
                    rc = cli.run(["owner", "claim"])
            finally:
                os.chdir(prev_cwd)

            self.assertEqual(rc, 0)
            self.assertTrue((explicit_data / "authz.json").is_file())
            self.assertFalse((home / ".local" / "share" / "vauxr" / "data" / "authz.json").exists())
            self.assertFalse((unrelated_cwd / "data" / "authz.json").exists())
            self.assertIn("http://192.0.2.20:8080", fake_out.getvalue())

    def test_owner_claim_preserves_interactive_tty_security_check(self) -> None:
        try:
            import vauxr.auth.cli  # noqa: F401
        except ImportError:
            self.skipTest("owner auth dependencies not installed in this Python environment")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            unrelated_cwd = root / "unrelated-cwd"
            home.mkdir()
            unrelated_cwd.mkdir()

            env = {
                "HOME": str(home),
                "NO_COLOR": "1",
            }
            non_tty_in = io.StringIO()
            non_tty_out = io.StringIO()
            non_tty_err = io.StringIO()
            prev_cwd = os.getcwd()
            try:
                os.chdir(unrelated_cwd)
                with (
                    mock.patch.dict(os.environ, env, clear=True),
                    mock.patch.object(sys, "stdin", non_tty_in),
                    mock.patch.object(sys, "stdout", non_tty_out),
                    mock.patch.object(sys, "stderr", non_tty_err),
                    self.assertRaises(SystemExit) as exc,
                ):
                    cli.run(["owner", "claim"])
            finally:
                os.chdir(prev_cwd)

            self.assertEqual(exc.exception.code, 2)
            self.assertIn("interactive private terminal", non_tty_err.getvalue())
            self.assertFalse((home / ".local" / "share" / "vauxr" / "data" / "authz.json").exists())
            self.assertFalse((unrelated_cwd / "data" / "authz.json").exists())


class TestUpdateCheck(unittest.TestCase):
    @staticmethod
    def _strip_ansi(text: str) -> str:
        import re

        return re.sub(r"\x1b\[[0-9;]*m", "", text)

    def test_cache_miss_hit_and_expiry_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = service.resolve_paths(env={"XDG_STATE_HOME": tmp}, home=Path(tmp))
            calls: list[float] = []

            def fake_fetch(timeout: float) -> str:
                calls.append(timeout)
                return "2026.12.13" if len(calls) == 1 else "2026.12.14"

            # Cache miss -> fetches and writes update-check.json atomically.
            info1 = update_check.check_for_update(
                paths.state_dir,
                current_version="2026.12.12",
                now=1_000_000.0,
                fetcher=fake_fetch,
            )
            self.assertEqual(info1, update_check.UpdateInfo("2026.12.12", "2026.12.13"))
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0], update_check.UPDATE_CHECK_TIMEOUT_SECONDS)

            cache_file = paths.state_dir / "update-check.json"
            self.assertTrue(cache_file.is_file())
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            self.assertEqual(cached["checked_at"], 1_000_000.0)
            self.assertEqual(cached["latest_version"], "2026.12.13")

            # Cache hit within 24h -> no network call.
            info2 = update_check.check_for_update(
                paths.state_dir,
                current_version="2026.12.12",
                now=1_000_000.0 + 86399.0,
                fetcher=fake_fetch,
            )
            self.assertEqual(info2, update_check.UpdateInfo("2026.12.12", "2026.12.13"))
            self.assertEqual(len(calls), 1)

            # Expired cache (>24h) -> refreshes from PyPI and updates cache.
            info3 = update_check.check_for_update(
                paths.state_dir,
                current_version="2026.12.12",
                now=1_000_000.0 + 86401.0,
                fetcher=fake_fetch,
            )
            self.assertEqual(info3, update_check.UpdateInfo("2026.12.12", "2026.12.14"))
            self.assertEqual(len(calls), 2)
            refreshed = json.loads(cache_file.read_text(encoding="utf-8"))
            self.assertEqual(refreshed["latest_version"], "2026.12.14")

    def test_version_comparison_newer_equal_older_and_fallback(self) -> None:
        self.assertTrue(update_check.is_newer_version("2026.12.12", "2026.12.13"))
        self.assertTrue(update_check.is_newer_version("2026.12.12rc1", "2026.12.12"))
        self.assertFalse(update_check.is_newer_version("2026.12.12", "2026.12.12"))
        self.assertFalse(update_check.is_newer_version("2026.12.13", "2026.12.12"))
        self.assertFalse(update_check.is_newer_version("2026.12.12", "2026.12.12rc1"))

        with mock.patch.dict(sys.modules, {"packaging": None, "packaging.version": None}):
            self.assertTrue(update_check.is_newer_version("2026.12.12", "2026.12.13"))
            self.assertTrue(update_check.is_newer_version("2026.12.12rc1", "2026.12.12"))
            self.assertFalse(update_check.is_newer_version("2026.12.12", "2026.12.12"))
            self.assertFalse(update_check.is_newer_version("2026.12.13", "2026.12.12"))
            self.assertFalse(update_check.is_newer_version("2026.12.12", "2026.12.12rc1"))

    def test_version_comparison_vcs_dev_and_post_versions(self) -> None:
        cases = [
            # Dev build ahead of latest PyPI release: must NOT nag to downgrade.
            ("2026.12.13.dev4+gabc1234", "2026.12.12", False),
            # Dev build of the same release: final release on PyPI is newer.
            ("2026.12.12.dev1+gabc1234", "2026.12.12", True),
            # Post-release comparisons (from YYYY.M.D-N tags).
            ("2026.12.12", "2026.12.12.post1", True),
            ("2026.12.12.post1", "2026.12.12", False),
            ("2026.12.12.post1", "2026.12.12.post2", True),
            ("2026.12.12.post2.dev1+gabc1234", "2026.12.12.post1", False),
            ("2026.12.12.post1.dev1+gabc1234", "2026.12.12.post1", True),
            ("2026.12.12.post1.dev1+gabc1234", "2026.12.12", False),
            # Fallback version when built without .git metadata.
            ("0.0.0.dev0", "2026.12.12", True),
            # Trailing zero normalization.
            ("2026.12.12", "2026.12.12.0", False),
        ]
        for current, latest, expected in cases:
            with self.subTest(mode="packaging", current=current, latest=latest):
                self.assertEqual(update_check.is_newer_version(current, latest), expected)
        with mock.patch.dict(sys.modules, {"packaging": None, "packaging.version": None}):
            for current, latest, expected in cases:
                with self.subTest(mode="fallback", current=current, latest=latest):
                    self.assertEqual(update_check.is_newer_version(current, latest), expected)

        with tempfile.TemporaryDirectory() as tmp:
            paths = service.resolve_paths(env={"XDG_STATE_HOME": tmp}, home=Path(tmp))
            self.assertIsNone(
                update_check.check_for_update(
                    paths.state_dir,
                    current_version="2026.12.13.dev4+gabc1234",
                    now=1_000_000.0,
                    fetcher=lambda _t: "2026.12.12",
                )
            )

    def test_network_timeout_and_error_silent_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = service.resolve_paths(env={"XDG_STATE_HOME": tmp}, home=Path(tmp))

            with mock.patch("urllib.request.urlopen", side_effect=TimeoutError("timed out")):
                self.assertIsNone(
                    update_check.check_for_update(
                        paths.state_dir,
                        current_version="2026.12.12",
                    )
                )
            self.assertFalse((paths.state_dir / "update-check.json").exists())

            with mock.patch("vauxr.update_check.write_json", side_effect=OSError("read-only")):
                info = update_check.check_for_update(
                    paths.state_dir,
                    current_version="2026.12.12",
                    fetcher=lambda _t: "2026.12.13",
                )
            self.assertEqual(info, update_check.UpdateInfo("2026.12.12", "2026.12.13"))

    def test_strict_suppression_and_interactive_notices(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = service.resolve_paths(env={"XDG_STATE_HOME": tmp}, home=Path(tmp))
            mgr = mock.MagicMock(spec=service.ServiceManager)
            mgr.paths = paths
            mgr.env = {}
            mgr.backend = "daemon"
            mgr.start.return_value = service.ServiceStatus(running=True, backend="daemon", pid=111)
            mgr.status.return_value = service.ServiceStatus(running=True, backend="daemon", pid=111)

            notice = update_check.UpdateInfo("2026.12.12", "2026.12.13")
            with mock.patch("vauxr.cli.check_for_update", return_value=notice) as check_mock:
                # 1. Suppressed on VAUXR_NO_UPDATE_CHECK=1 even with TTY.
                tty_out = _FakeTTY()
                with (
                    mock.patch.dict(os.environ, {"VAUXR_NO_UPDATE_CHECK": "1"}, clear=True),
                    mock.patch.object(sys, "stdout", tty_out),
                ):
                    cli._cmd_status(
                        argparse.Namespace(json=False),
                        manager=mgr,
                        probe=lambda _p: cli.HealthCheckResult(reachable=True, status_code=200),
                    )
                check_mock.assert_not_called()
                self.assertNotIn("Update available:", tty_out.getvalue())

                # 2. Suppressed on CI=true even with TTY.
                tty_out = _FakeTTY()
                with (
                    mock.patch.dict(os.environ, {"CI": "true"}, clear=True),
                    mock.patch.object(sys, "stdout", tty_out),
                ):
                    cli._cmd_up(
                        argparse.Namespace(timeout=1.0),
                        manager=mgr,
                        probe=lambda _p: cli.HealthCheckResult(reachable=True, status_code=200),
                    )
                check_mock.assert_not_called()
                self.assertNotIn("Update available:", tty_out.getvalue())

                # 3. Suppressed on non-TTY stdout.
                non_tty = io.StringIO()
                with (
                    mock.patch.dict(os.environ, {}, clear=True),
                    mock.patch.object(sys, "stdout", non_tty),
                ):
                    cli._cmd_status(
                        argparse.Namespace(json=False),
                        manager=mgr,
                        probe=lambda _p: cli.HealthCheckResult(reachable=True, status_code=200),
                    )
                check_mock.assert_not_called()
                self.assertNotIn("Update available:", non_tty.getvalue())

                # 4. Suppressed on vauxr status --json even with TTY.
                tty_json = _FakeTTY()
                with (
                    mock.patch.dict(os.environ, {}, clear=True),
                    mock.patch.object(sys, "stdout", tty_json),
                ):
                    cli._cmd_status(
                        argparse.Namespace(json=True),
                        manager=mgr,
                        probe=lambda _p: cli.HealthCheckResult(reachable=True, status_code=200),
                    )
                check_mock.assert_not_called()
                parsed = json.loads(tty_json.getvalue())
                self.assertEqual(parsed["service"]["state"], "running")

                # 5. Interactive TTY vauxr status prints 1-line notice.
                tty_status = _FakeTTY()
                with (
                    mock.patch.dict(os.environ, {}, clear=True),
                    mock.patch.object(sys, "stdout", tty_status),
                ):
                    cli._cmd_status(
                        argparse.Namespace(json=False),
                        manager=mgr,
                        probe=lambda _p: cli.HealthCheckResult(reachable=True, status_code=200),
                    )
                check_mock.assert_called_once_with(paths.state_dir)
                self.assertIn(
                    "Update available: 2026.12.12 -> 2026.12.13 — run vauxr update",
                    self._strip_ansi(tty_status.getvalue()),
                )

                # 6. Interactive TTY vauxr up prints 1-line notice.
                check_mock.reset_mock()
                tty_up = _FakeTTY()
                with (
                    mock.patch.dict(os.environ, {}, clear=True),
                    mock.patch.object(sys, "stdout", tty_up),
                ):
                    cli._cmd_up(
                        argparse.Namespace(timeout=1.0),
                        manager=mgr,
                        probe=lambda _p: cli.HealthCheckResult(reachable=True, status_code=200),
                    )
                check_mock.assert_called_once_with(paths.state_dir)
                self.assertIn(
                    "Update available: 2026.12.12 -> 2026.12.13 — run vauxr update",
                    self._strip_ansi(tty_up.getvalue()),
                )

    def test_launchd_restart_and_stop_wait_for_previous_process_exit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            paths = service.resolve_paths(env={}, home=home)
            events: list[str] = []
            alive_checks = iter([True, True, False])

            def fake_runner(cmd: list[str] | tuple[str, ...], _timeout: float) -> service.CommandResult:
                argv = list(cmd)
                if argv[:2] == ["launchctl", "print"]:
                    return service.CommandResult(0, "state = running\npid = 98765\n", "")
                events.append(argv[1])
                return service.CommandResult(0, "", "")

            mgr = service.ServiceManager(
                paths=paths,
                backend="launchd",
                env={},
                home=home,
                command=["/usr/local/bin/python3.12", "-m", "vauxr"],
                runner=fake_runner,
            )

            def fake_alive(_pid: int) -> bool:
                alive = next(alive_checks, False)
                events.append(f"alive:{alive}")
                return alive

            with (
                mock.patch("vauxr.service.is_pid_alive", side_effect=fake_alive),
                mock.patch("vauxr.service.time.sleep") as sleep_mock,
            ):
                mgr.start()

            self.assertEqual(
                events,
                ["bootout", "alive:True", "alive:True", "alive:False", "bootstrap"],
            )
            self.assertEqual(sleep_mock.call_count, 2)

            events.clear()
            stop_checks = iter([True, False])
            with (
                mock.patch("vauxr.service.is_pid_alive", side_effect=lambda _pid: next(stop_checks, False)),
                mock.patch("vauxr.service.time.sleep") as stop_sleep,
            ):
                was_running = mgr.stop()
            self.assertTrue(was_running)
            self.assertEqual(events, ["bootout"])
            self.assertEqual(stop_sleep.call_count, 1)


if __name__ == "__main__":
    unittest.main()
