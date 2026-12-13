"""Unified Tailscale-style CLI for the Vauxr voice gateway."""

from __future__ import annotations

import argparse
import getpass
import importlib.metadata
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from vauxr.config_files import seed_json
from vauxr.service import (
    LOG_LEVEL_VALUES,
    BackendKind,
    ServiceManager,
    ServicePaths,
    apply_service_path_defaults,
    is_linger_enabled,
)
from vauxr.update_check import check_for_update, should_check_for_updates

LOG_LEVELS: tuple[str, ...] = tuple(LOG_LEVEL_VALUES.keys())


def _parse_log_level(value: str) -> str:
    normalized = value.strip().lower()
    if normalized not in LOG_LEVEL_VALUES:
        choices = ", ".join(LOG_LEVELS)
        raise argparse.ArgumentTypeError(f"invalid log level {value!r} (choose from {choices})")
    return normalized


@dataclass(frozen=True)
class LocalStateSummary:
    """Zero-auth summary of local config, devices, and active agent state."""

    portal_url: str
    http_port: int
    registered_devices: int
    active_agent_id: str | None
    active_agent_name: str | None


@dataclass(frozen=True)
class HealthCheckResult:
    """Result of a loopback HTTP readiness probe."""

    reachable: bool
    status_code: int | None = None
    error: str = ""


def colors_enabled(
    stream: TextIO | None = None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Return True when ANSI colors should be emitted for the given stream."""
    source = os.environ if env is None else env
    if source.get("NO_COLOR", ""):
        return False
    force = source.get("FORCE_COLOR", "")
    if force:
        return force != "0"
    target = sys.stdout if stream is None else stream
    return bool(getattr(target, "isatty", lambda: False)())


class _Style:
    """Cohesive Vauxr ANSI styling helper that degrades to plain text when disabled."""

    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled

    def _wrap(self, code: str, text: str) -> str:
        if not self.enabled:
            return text
        return f"\033[{code}m{text}\033[0m"

    def purple(self, text: str) -> str:
        return self._wrap("1;38;5;141", text)

    def cyan(self, text: str) -> str:
        return self._wrap("36", text)

    def cyan_bold(self, text: str) -> str:
        return self._wrap("1;36", text)

    def green(self, text: str) -> str:
        return self._wrap("32", text)

    def green_bold(self, text: str) -> str:
        return self._wrap("1;32", text)

    def yellow(self, text: str) -> str:
        return self._wrap("33", text)

    def red(self, text: str) -> str:
        return self._wrap("1;31", text)

    def dim(self, text: str) -> str:
        return self._wrap("2", text)

    def bold(self, text: str) -> str:
        return self._wrap("1", text)


LOGO_LINES: tuple[str, ...] = (
    "██╗   ██╗ █████╗ ██╗   ██╗██╗  ██╗██████╗",
    "██║   ██║██╔══██╗██║   ██║╚██╗██╔╝██╔══██╗",
    "╚██╗ ██╔╝███████║██║   ██║ ╚███╔╝ ██████╔╝",
    " ╚████╔╝ ██╔══██║╚██████╔╝ ██╔██╗ ██╔══██╗",
    "  ╚═══╝  ╚═╝  ╚═╝ ╚═════╝ ╚═╝  ╚═╝╚═╝  ╚═╝",
)


def render_logo(style: _Style) -> str:
    """Return the styled Vauxr ASCII/Unicode banner, or empty string when color is off."""
    if not style.enabled:
        return ""
    body = "\n".join(style.purple(line) for line in LOGO_LINES)
    tagline = style.cyan("open-source voice gateway")
    return f"{body}\n{tagline}\n"


def _style(stream: TextIO | None = None) -> _Style:
    return _Style(colors_enabled(stream=stream))


def _maybe_print_update_notice(
    paths: ServicePaths,
    style: _Style,
    *,
    env: Mapping[str, str] | None = None,
    json_output: bool = False,
) -> None:
    merged_env = {**os.environ, **(env or {})}
    if not should_check_for_updates(stream=sys.stdout, env=merged_env, json_output=json_output):
        return
    update = check_for_update(paths.state_dir)
    if update is None:
        return
    print(
        f"{style.yellow('Update available:')} "
        f"{style.dim(update.current_version)} {style.dim('->')} {style.bold(update.latest_version)} "
        f"{style.dim('—')} run {style.cyan('vauxr update')}"
    )


def _package_version() -> str:
    try:
        return importlib.metadata.version("vauxr")
    except importlib.metadata.PackageNotFoundError:
        return "0.0.0-dev"


def _read_json_dict(path: Path) -> dict[str, object]:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _parse_int(value: object, default: int) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return default
    return default


def resolve_http_port(config_data: Mapping[str, object], env: Mapping[str, str]) -> int:
    """Resolve the configured HTTP port from config.json, env, or default 8080."""
    server = config_data.get("server")
    if isinstance(server, Mapping) and "http_port" in server:
        port = _parse_int(server["http_port"], 8080)
        if 1 <= port <= 65535:
            return port
    raw_env = env.get("HTTP_PORT", "").strip()
    if raw_env:
        port = _parse_int(raw_env, 8080)
        if 1 <= port <= 65535:
            return port
    return 8080


def resolve_portal_url(config_data: Mapping[str, object], env: Mapping[str, str], http_port: int) -> str:
    """Resolve the user-facing portal URL from config.json, env, or default localhost."""
    owner = config_data.get("owner")
    if isinstance(owner, Mapping):
        origin = owner.get("origin")
        if isinstance(origin, str) and origin.strip():
            return origin.strip().rstrip("/")

    https_origin = env.get("OWNER_HTTPS_ORIGIN", "").strip()
    if https_origin:
        return https_origin.rstrip("/")

    http_origin = env.get("OWNER_HTTP_ORIGIN", "").strip()
    if http_origin:
        return http_origin.rstrip("/")

    return f"http://localhost:{http_port}"


def read_local_state(
    paths: ServicePaths,
    env: Mapping[str, str] | None = None,
) -> LocalStateSummary:
    """Read local config.json, devices.json, and agents.json with zero authentication."""
    source_env = os.environ if env is None else env
    config_data = _read_json_dict(paths.config_file)
    http_port = resolve_http_port(config_data, source_env)
    portal_url = resolve_portal_url(config_data, source_env, http_port)

    devices_data = _read_json_dict(paths.data_dir / "devices.json")
    registered_devices = sum(1 for value in devices_data.values() if isinstance(value, dict))

    agents_data = _read_json_dict(paths.data_dir / "agents.json")
    raw_active = agents_data.get("active_agent")
    active_id = raw_active.strip() if isinstance(raw_active, str) and raw_active.strip() else None
    active_name: str | None = None
    raw_agents = agents_data.get("agents")
    if active_id and isinstance(raw_agents, list):
        for entry in raw_agents:
            if isinstance(entry, dict) and entry.get("id") == active_id:
                name = entry.get("name")
                if isinstance(name, str) and name.strip():
                    active_name = name.strip()
                break

    return LocalStateSummary(
        portal_url=portal_url,
        http_port=http_port,
        registered_devices=registered_devices,
        active_agent_id=active_id,
        active_agent_name=active_name,
    )


def probe_loopback_http(port: int, *, timeout: float = 1.5) -> HealthCheckResult:
    """Check whether the local Vauxr HTTP listener is accepting connections."""
    url = f"http://127.0.0.1:{port}/"
    req = urllib.request.Request(url, method="GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            return HealthCheckResult(reachable=True, status_code=resp.status)
    except urllib.error.HTTPError as exc:
        # Any HTTP status from the listener confirms the server is reachable.
        return HealthCheckResult(reachable=True, status_code=exc.code)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        return HealthCheckResult(reachable=False, error=str(reason))


def initialize_default_files(paths: ServicePaths) -> None:
    """Create default config.json and data/state directories if they do not exist."""
    paths.config_dir.mkdir(parents=True, exist_ok=True)
    paths.data_dir.mkdir(parents=True, exist_ok=True)
    paths.state_dir.mkdir(parents=True, exist_ok=True)
    if not (paths.config_file.exists() or paths.config_file.is_symlink()):
        seed_json(paths.config_file, {})


def detect_update_command(
    spec: str | None = None,
    *,
    executable: str | None = None,
    which: Callable[[str], str | None] = shutil.which,
    has_pip: bool | None = None,
) -> list[str]:
    """Determine the appropriate in-place upgrade command for this installation."""
    exe = sys.executable if executable is None else executable
    parts = [part.lower() for part in Path(exe).parts]
    target = spec.strip() if spec and spec.strip() else "vauxr"

    if "pipx" in parts and which("pipx") is not None:
        if spec and spec.strip():
            return ["pipx", "install", "--force", target]
        return ["pipx", "upgrade", "vauxr"]

    if "uv" in parts and "tools" in parts and which("uv") is not None:
        if spec and spec.strip():
            return ["uv", "tool", "install", "--upgrade", target]
        return ["uv", "tool", "upgrade", "vauxr"]

    pip_available = (
        has_pip
        if has_pip is not None
        else (importlib.util.find_spec("pip") is not None if exe == sys.executable else True)
    )
    if not pip_available and which("uv") is not None:
        return ["uv", "pip", "install", "--python", exe, "--upgrade", target]

    return [exe, "-m", "pip", "install", "--upgrade", target]


def _wait_for_ready(
    manager: ServiceManager,
    http_port: int,
    *,
    timeout: float = 10.0,
    probe: Callable[[int], HealthCheckResult] = probe_loopback_http,
) -> tuple[bool, HealthCheckResult]:
    deadline = time.monotonic() + max(0.2, timeout)
    last_health = HealthCheckResult(reachable=False, error="timed out waiting for server")
    while time.monotonic() < deadline:
        status = manager.status()
        if not status.running:
            return False, HealthCheckResult(reachable=False, error="service exited during startup")
        last_health = probe(http_port)
        if last_health.reachable:
            return True, last_health
        time.sleep(0.2)
    return manager.status().running, last_health


def _cmd_serve(args: argparse.Namespace) -> int:
    if args.config_file:
        cfg_file = Path(args.config_file).expanduser()
        os.environ["VAUXR_CONFIG_FILE"] = str(cfg_file)
        os.environ["VAUXR_CONFIG_DIR"] = str(cfg_file.parent)
    elif args.config_dir:
        os.environ["VAUXR_CONFIG_DIR"] = str(Path(args.config_dir).expanduser())
    if args.data_dir:
        os.environ["VAUXR_DATA_DIR"] = str(Path(args.data_dir).expanduser())
    if args.http_port is not None:
        os.environ["HTTP_PORT"] = str(args.http_port)
    if args.ws_port is not None:
        os.environ["WS_PORT"] = str(args.ws_port)
    if args.log_level:
        os.environ["LOG_LEVEL"] = args.log_level

    from vauxr.config import reset_config
    from vauxr.server import main as server_main

    st = _style(sys.stdout)
    print(f"{st.purple('Vauxr')} {st.dim('foreground server starting...')}")
    reset_config()
    server_main()
    return 0


def _cmd_up(
    args: argparse.Namespace,
    *,
    manager: ServiceManager | None = None,
    probe: Callable[[int], HealthCheckResult] = probe_loopback_http,
    linger_check: Callable[[], bool] | None = None,
) -> int:
    st = _style(sys.stdout)
    err_st = _style(sys.stderr)
    logo = render_logo(st)
    if logo:
        print(logo)
    svc = manager if manager is not None else ServiceManager()
    log_level = getattr(args, "log_level", None)
    if log_level:
        svc.env["LOG_LEVEL"] = log_level
    initialize_default_files(svc.paths)
    try:
        status = svc.start()
    except RuntimeError as exc:
        print(f"{err_st.red('✗')} Failed to start Vauxr: {exc}", file=sys.stderr)
        return 1

    summary = read_local_state(svc.paths, svc.env)
    alive, health = _wait_for_ready(svc, summary.http_port, timeout=args.timeout, probe=probe)
    if not alive:
        print(
            f"{err_st.red('✗')} Vauxr failed to stay running ({health.error}). "
            f"Check logs with: {err_st.cyan('vauxr logs')}",
            file=sys.stderr,
        )
        return 1

    current = svc.status()
    pid_info = f", pid {current.pid}" if current.pid else ""
    ready_note = "" if health.reachable else f" {st.yellow('(starting up)')}"
    check_mark = f"{st.green_bold('✓')} " if st.enabled else ""
    print(f"{check_mark}{st.green_bold('Vauxr is up')} {st.dim(f'({status.backend}{pid_info})')}{ready_note}.")
    print(f"{st.purple('Portal:')} {st.cyan(summary.portal_url)}")

    if status.backend == "systemd":
        check = linger_check if linger_check is not None else is_linger_enabled
        if not check():
            user = getpass.getuser()
            cmd = st.cyan(f"loginctl enable-linger {user}")
            print(f"{st.yellow('Tip:')} run '{cmd}' so Vauxr keeps running after you log out.")
    _maybe_print_update_notice(svc.paths, st, env=svc.env)
    return 0


def _cmd_down(*, manager: ServiceManager | None = None) -> int:
    st = _style(sys.stdout)
    err_st = _style(sys.stderr)
    svc = manager if manager is not None else ServiceManager()
    try:
        was_running = svc.stop()
    except RuntimeError as exc:
        print(f"{err_st.red('✗')} Failed to stop Vauxr: {exc}", file=sys.stderr)
        return 1
    if was_running:
        check_mark = f"{st.green_bold('✓')} " if st.enabled else ""
        print(f"{check_mark}Vauxr stopped {st.dim(f'({svc.backend})')}.")
    else:
        print(f"{st.dim(f'Vauxr is not running ({svc.backend}).')}")
    return 0


def _cmd_status(
    args: argparse.Namespace,
    *,
    manager: ServiceManager | None = None,
    probe: Callable[[int], HealthCheckResult] = probe_loopback_http,
) -> int:
    svc = manager if manager is not None else ServiceManager()
    status = svc.status()
    summary = read_local_state(svc.paths, svc.env)
    health = probe(summary.http_port)

    if args.json:
        payload = {
            "service": {
                "state": "running" if status.running else "stopped",
                "backend": status.backend,
                "pid": status.pid,
            },
            "portal_url": summary.portal_url,
            "http_health": {
                "reachable": health.reachable,
                "status_code": health.status_code,
                "error": health.error,
            },
            "devices": {"registered": summary.registered_devices},
            "active_agent": {
                "id": summary.active_agent_id,
                "name": summary.active_agent_name,
            },
            "paths": {
                "config_file": str(svc.paths.config_file),
                "data_dir": str(svc.paths.data_dir),
                "state_dir": str(svc.paths.state_dir),
            },
        }
        print(json.dumps(payload, indent=2))
        return 0

    st = _style(sys.stdout)
    state_label = st.green_bold("running") if status.running else st.yellow("stopped")
    pid_part = f", pid {status.pid}" if status.pid else ""
    health_label = (
        st.green(f"ok (HTTP {health.status_code})")
        if health.reachable
        else st.red(f"unreachable ({health.error})")
    )
    if summary.active_agent_name and summary.active_agent_id:
        agent_label = f"{summary.active_agent_name} {st.dim(f'({summary.active_agent_id})')}"
    elif summary.active_agent_id:
        agent_label = summary.active_agent_id
    else:
        agent_label = st.dim("none")

    print(f"{st.purple('Service:')} {state_label} {st.dim(f'({status.backend}{pid_part})')}")
    print(f"{st.purple('Portal:')}  {st.cyan(summary.portal_url)}")
    print(f"{st.purple('Health:')}  {health_label}")
    print(f"{st.purple('Devices:')} {summary.registered_devices} registered")
    print(f"{st.purple('Agent:')}   {agent_label}")
    print(f"{st.dim('Config:')}  {st.dim(str(svc.paths.config_file))}")
    print(f"{st.dim('Data:')}    {st.dim(str(svc.paths.data_dir))}")
    _maybe_print_update_notice(svc.paths, st, env=svc.env, json_output=bool(args.json))
    return 0


def _cmd_logs(args: argparse.Namespace, *, manager: ServiceManager | None = None) -> int:
    svc = manager if manager is not None else ServiceManager()
    return svc.read_logs(
        lines=args.lines,
        follow=args.follow,
        level=getattr(args, "level", None),
    )


def _cmd_update(
    args: argparse.Namespace,
    *,
    manager: ServiceManager | None = None,
    run_upgrade: Callable[[Sequence[str]], int] | None = None,
    probe: Callable[[int], HealthCheckResult] = probe_loopback_http,
) -> int:
    st = _style(sys.stdout)
    err_st = _style(sys.stderr)
    svc = manager if manager is not None else ServiceManager()
    was_running = svc.status().running
    cmd = detect_update_command(args.spec)
    print(f"{st.purple('==>')} Updating Vauxr via: {st.cyan(' '.join(cmd))}")

    if run_upgrade is not None:
        code = run_upgrade(cmd)
    else:
        completed = subprocess.run(cmd, check=False)
        code = completed.returncode

    if code != 0:
        print(f"{err_st.red('✗')} Update command failed with exit code {code}.", file=sys.stderr)
        return code

    if was_running:
        print(f"{st.purple('==>')} Restarting Vauxr service...")
        svc.stop()
        svc.start()
        summary = read_local_state(svc.paths, svc.env)
        alive, _ = _wait_for_ready(svc, summary.http_port, timeout=10.0, probe=probe)
        if not alive:
            print(
                f"{err_st.red('✗')} Vauxr failed to restart after update. "
                f"Check logs with: {err_st.cyan('vauxr logs')}",
                file=sys.stderr,
            )
            return 1
        check_mark = f"{st.green_bold('✓')} " if st.enabled else ""
        print(f"{check_mark}{st.green_bold('Vauxr updated and restarted.')} Portal: {st.cyan(summary.portal_url)}")
    else:
        check_mark = f"{st.green_bold('✓')} " if st.enabled else ""
        print(f"{check_mark}{st.green_bold('Vauxr updated.')}")
    return 0


def _cmd_owner(argv: list[str]) -> int:
    # Bind the same ServicePaths defaults used by `vauxr up` / `vauxr status`
    # when VAUXR_* path env vars are unset so `vauxr owner` reads/writes
    # authz.json and config.json in the managed service directories rather than
    # falling back to ./data in the caller's working directory.
    from vauxr.auth.cli import main as owner_main
    from vauxr.config import reset_config

    tracked_keys = ("VAUXR_DATA_DIR", "VAUXR_CONFIG_DIR", "VAUXR_CONFIG_FILE")
    prior = {key: os.environ.get(key) for key in tracked_keys}
    try:
        apply_service_path_defaults()
        reset_config()
        owner_main(argv)
        return 0
    finally:
        for key, value in prior.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        reset_config()


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level Tailscale-style argument parser for Vauxr."""
    st = _style(sys.stdout)
    logo = render_logo(st)
    desc = f"{logo}\n{st.purple('Vauxr')} voice gateway CLI" if logo else "Vauxr voice gateway CLI"
    parser = argparse.ArgumentParser(
        prog="vauxr",
        description=desc,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"vauxr {_package_version()}",
    )
    sub = parser.add_subparsers(dest="subcommand", metavar="<command>")

    serve = sub.add_parser("serve", help="Run the Vauxr server in the foreground")
    serve.add_argument("--config-dir", help="Directory containing config.json")
    serve.add_argument("--config-file", help="Path to config.json")
    serve.add_argument("--data-dir", help="Directory for persistent state")
    serve.add_argument("--http-port", type=int, help="HTTP API and portal port")
    serve.add_argument("--ws-port", type=int, help="Device WebSocket port")
    serve.add_argument(
        "--log-level",
        type=_parse_log_level,
        metavar="LEVEL",
        help="Log level (debug, info, warning, error, critical)",
    )

    up = sub.add_parser("up", help="Initialize config/data and start Vauxr in the background")
    up.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        help="Seconds to wait for HTTP readiness (default: 10)",
    )
    up.add_argument(
        "--log-level",
        type=_parse_log_level,
        metavar="LEVEL",
        help="Log level persisted to the background service (debug, info, warning, error, critical)",
    )

    sub.add_parser("down", help="Stop the background Vauxr service")

    status = sub.add_parser("status", help="Show service status, portal URL, devices, and health")
    status.add_argument("--json", action="store_true", help="Emit machine-readable JSON status")

    logs = sub.add_parser("logs", help="Show or follow Vauxr server logs")
    logs.add_argument("-f", "--follow", action="store_true", help="Follow live log output")
    logs.add_argument("-n", "--lines", type=int, default=50, help="Number of recent lines (default: 50)")
    logs.add_argument(
        "--level",
        type=_parse_log_level,
        metavar="LEVEL",
        help="Minimum log level to display (debug, info, warning, error, critical)",
    )

    update = sub.add_parser("update", help="Upgrade Vauxr in place and restart if running")
    update.add_argument("--spec", help="Optional package specifier, wheel path, or VCS URL")

    owner = sub.add_parser("owner", help="Local owner console commands (generate-token, claim, recover)")
    owner.add_argument(
        "owner_args",
        nargs=argparse.REMAINDER,
        help="Owner console subcommand (generate-token, claim, recover)",
    )
    return parser


def run(
    argv: Sequence[str] | None = None,
    *,
    manager: ServiceManager | None = None,
    backend: BackendKind | None = None,
) -> int:
    """Execute the Vauxr CLI and return an integer exit code."""
    parser = build_parser()
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if not raw_args:
        parser.print_help()
        return 0

    if raw_args[0] == "owner":
        return _cmd_owner(raw_args[1:])

    args = parser.parse_args(raw_args)
    if args.subcommand is None:
        parser.print_help()
        return 0

    if args.subcommand == "serve":
        return _cmd_serve(args)

    svc = manager if manager is not None else ServiceManager(backend=backend)
    if args.subcommand == "up":
        return _cmd_up(args, manager=svc)
    if args.subcommand == "down":
        return _cmd_down(manager=svc)
    if args.subcommand == "status":
        return _cmd_status(args, manager=svc)
    if args.subcommand == "logs":
        return _cmd_logs(args, manager=svc)
    if args.subcommand == "update":
        return _cmd_update(args, manager=svc)

    parser.print_help()
    return 0


def main(argv: Sequence[str] | None = None) -> None:
    """Console script entry point for vauxr."""
    raise SystemExit(run(argv))


if __name__ == "__main__":
    main()
