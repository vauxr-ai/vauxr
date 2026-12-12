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

from vauxr.config_files import seed_json
from vauxr.service import (
    BackendKind,
    ServiceManager,
    ServicePaths,
    is_linger_enabled,
)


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
    svc = manager if manager is not None else ServiceManager()
    initialize_default_files(svc.paths)
    try:
        status = svc.start()
    except RuntimeError as exc:
        print(f"Failed to start Vauxr: {exc}", file=sys.stderr)
        return 1

    summary = read_local_state(svc.paths, svc.env)
    alive, health = _wait_for_ready(svc, summary.http_port, timeout=args.timeout, probe=probe)
    if not alive:
        print(
            f"Vauxr failed to stay running ({health.error}). Check logs with: vauxr logs",
            file=sys.stderr,
        )
        return 1

    current = svc.status()
    pid_info = f", pid {current.pid}" if current.pid else ""
    ready_note = "" if health.reachable else " (starting up)"
    print(f"Vauxr is up ({status.backend}{pid_info}){ready_note}.")
    print(f"Portal: {summary.portal_url}")

    if status.backend == "systemd":
        check = linger_check if linger_check is not None else is_linger_enabled
        if not check():
            user = getpass.getuser()
            print(
                f"Tip: run 'loginctl enable-linger {user}' so Vauxr keeps running after you log out."
            )
    return 0


def _cmd_down(*, manager: ServiceManager | None = None) -> int:
    svc = manager if manager is not None else ServiceManager()
    try:
        was_running = svc.stop()
    except RuntimeError as exc:
        print(f"Failed to stop Vauxr: {exc}", file=sys.stderr)
        return 1
    if was_running:
        print(f"Vauxr stopped ({svc.backend}).")
    else:
        print(f"Vauxr is not running ({svc.backend}).")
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

    state_label = "running" if status.running else "stopped"
    pid_part = f", pid {status.pid}" if status.pid else ""
    health_label = (
        f"ok (HTTP {health.status_code})"
        if health.reachable
        else f"unreachable ({health.error})"
    )
    if summary.active_agent_name and summary.active_agent_id:
        agent_label = f"{summary.active_agent_name} ({summary.active_agent_id})"
    elif summary.active_agent_id:
        agent_label = summary.active_agent_id
    else:
        agent_label = "none"

    print(f"Service: {state_label} ({status.backend}{pid_part})")
    print(f"Portal:  {summary.portal_url}")
    print(f"Health:  {health_label}")
    print(f"Devices: {summary.registered_devices} registered")
    print(f"Agent:   {agent_label}")
    print(f"Config:  {svc.paths.config_file}")
    print(f"Data:    {svc.paths.data_dir}")
    return 0


def _cmd_logs(args: argparse.Namespace, *, manager: ServiceManager | None = None) -> int:
    svc = manager if manager is not None else ServiceManager()
    return svc.read_logs(lines=args.lines, follow=args.follow)


def _cmd_update(
    args: argparse.Namespace,
    *,
    manager: ServiceManager | None = None,
    run_upgrade: Callable[[Sequence[str]], int] | None = None,
    probe: Callable[[int], HealthCheckResult] = probe_loopback_http,
) -> int:
    svc = manager if manager is not None else ServiceManager()
    was_running = svc.status().running
    cmd = detect_update_command(args.spec)
    print(f"Updating Vauxr via: {' '.join(cmd)}")

    if run_upgrade is not None:
        code = run_upgrade(cmd)
    else:
        completed = subprocess.run(cmd, check=False)
        code = completed.returncode

    if code != 0:
        print(f"Update command failed with exit code {code}.", file=sys.stderr)
        return code

    if was_running:
        print("Restarting Vauxr service...")
        svc.stop()
        svc.start()
        summary = read_local_state(svc.paths, svc.env)
        alive, _ = _wait_for_ready(svc, summary.http_port, timeout=10.0, probe=probe)
        if not alive:
            print(
                "Vauxr failed to restart after update. Check logs with: vauxr logs",
                file=sys.stderr,
            )
            return 1
        print(f"Vauxr updated and restarted. Portal: {summary.portal_url}")
    else:
        print("Vauxr updated.")
    return 0


def _cmd_owner(argv: list[str]) -> int:
    from vauxr.auth.cli import main as owner_main

    owner_main(argv)
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level Tailscale-style argument parser for Vauxr."""
    parser = argparse.ArgumentParser(
        prog="vauxr",
        description="Vauxr voice gateway CLI",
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
    serve.add_argument("--log-level", help="Log level (debug, info, warning, error, critical)")

    up = sub.add_parser("up", help="Initialize config/data and start Vauxr in the background")
    up.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        help="Seconds to wait for HTTP readiness (default: 10)",
    )

    sub.add_parser("down", help="Stop the background Vauxr service")

    status = sub.add_parser("status", help="Show service status, portal URL, devices, and health")
    status.add_argument("--json", action="store_true", help="Emit machine-readable JSON status")

    logs = sub.add_parser("logs", help="Show or follow Vauxr server logs")
    logs.add_argument("-f", "--follow", action="store_true", help="Follow live log output")
    logs.add_argument("-n", "--lines", type=int, default=50, help="Number of recent lines (default: 50)")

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
