"""Three-tier background service manager for Vauxr (launchd, systemd --user, daemon)."""

from __future__ import annotations

import getpass
import os
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import time
from collections import deque
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TextIO

BackendKind = Literal["launchd", "systemd", "daemon"]

LAUNCHD_LABEL = "ai.vauxr"
SYSTEMD_UNIT_NAME = "vauxr.service"

LOG_LEVEL_VALUES: dict[str, int] = {
    "debug": 10,
    "info": 20,
    "warning": 30,
    "error": 40,
    "critical": 50,
}
_LOG_PREFIX_RE = re.compile(
    r"^(?:[A-Z][a-z]{2}\s+\d+\s+\d{2}:\d{2}:\d{2}\s+\S+?\s+\S+?:\s+)?"
    r"(?:\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?\s+)?"
    r"\[?(DEBUG|INFO|WARNING|WARN|ERROR|CRITICAL)(?=[:\]\s])"
)
_LOG_LEVEL_RE = re.compile(
    r"(?:^|:\s+|\s+\[|\s+)(DEBUG|INFO|WARNING|WARN|ERROR|CRITICAL)(?=[:\]\s])"
)


def parse_log_line_level(line: str) -> int | None:
    """Return the numeric log level for a formatted log line, or None if unleveled."""
    match = _LOG_PREFIX_RE.match(line) or _LOG_LEVEL_RE.search(line)
    if match is None:
        return None
    token = match.group(1).lower()
    if token == "warn":
        token = "warning"
    return LOG_LEVEL_VALUES.get(token)


class _LogLevelFilter:
    """Stateful line filter that keeps records >= min_level and their continuation lines."""

    def __init__(self, level: str) -> None:
        normalized = level.strip().lower()
        if normalized not in LOG_LEVEL_VALUES:
            raise ValueError(f"Unsupported log level: {level!r}")
        self.min_level = LOG_LEVEL_VALUES[normalized]
        self._last_included: bool = self.min_level <= LOG_LEVEL_VALUES["info"]

    def accept(self, line: str) -> bool:
        detected = parse_log_line_level(line)
        if detected is not None:
            self._last_included = detected >= self.min_level
        return self._last_included

_PASSTHROUGH_PREFIXES = (
    "VAUXR_",
    "OPENCLAW_",
    "OWNER_",
    "REALTIME_",
    "HTTPS_",
    "ACME_",
    "STT_",
    "TTS_",
    "WHISPER_",
    "PIPER_",
    "DEVICE_",
)
_PASSTHROUGH_KEYS = frozenset({
    "HTTP_PORT",
    "WS_PORT",
    "LOG_LEVEL",
    "STREAMING_TTS_IDLE_PAUSE_MS",
    "OPERATOR_TOKEN",
    "OPENAI_API_KEY",
    "HUSH_API_KEY",
})


@dataclass(frozen=True)
class ServicePaths:
    """Resolved config, data, and runtime state paths for Vauxr."""

    config_file: Path
    config_dir: Path
    data_dir: Path
    state_dir: Path
    pid_file: Path
    log_file: Path


@dataclass(frozen=True)
class ServiceStatus:
    """Point-in-time status of the background Vauxr service."""

    running: bool
    backend: BackendKind
    pid: int | None = None
    detail: str = ""


@dataclass(frozen=True)
class CommandResult:
    """Minimal subprocess result used by service manager backends."""

    returncode: int
    stdout: str = ""
    stderr: str = ""


CommandRunner = Callable[[Sequence[str], float], CommandResult]


def _default_runner(cmd: Sequence[str], timeout: float = 10.0) -> CommandResult:
    try:
        completed = subprocess.run(
            list(cmd),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return CommandResult(completed.returncode, completed.stdout, completed.stderr)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return CommandResult(127, "", str(exc))


def _xdg_dir(env: Mapping[str, str], var: str, fallback: Path) -> Path:
    raw = env.get(var, "").strip()
    if raw:
        return Path(raw).expanduser()
    return fallback


def resolve_paths(
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> ServicePaths:
    """Resolve XDG-compliant paths while honoring explicit VAUXR_* overrides."""
    source = os.environ if env is None else env
    user_home = Path.home() if home is None else home

    raw_config_file = source.get("VAUXR_CONFIG_FILE", "").strip()
    raw_config_dir = source.get("VAUXR_CONFIG_DIR", "").strip()
    if raw_config_file:
        config_file = Path(raw_config_file).expanduser()
        config_dir = config_file.parent
    elif raw_config_dir:
        config_dir = Path(raw_config_dir).expanduser()
        config_file = config_dir / "config.json"
    else:
        config_dir = _xdg_dir(source, "XDG_CONFIG_HOME", user_home / ".config") / "vauxr"
        config_file = config_dir / "config.json"

    raw_data_dir = source.get("VAUXR_DATA_DIR", "").strip()
    if raw_data_dir:
        data_dir = Path(raw_data_dir).expanduser()
    else:
        data_dir = _xdg_dir(source, "XDG_DATA_HOME", user_home / ".local" / "share") / "vauxr" / "data"

    state_dir = _xdg_dir(source, "XDG_STATE_HOME", user_home / ".local" / "state") / "vauxr"
    return ServicePaths(
        config_file=config_file,
        config_dir=config_dir,
        data_dir=data_dir,
        state_dir=state_dir,
        pid_file=state_dir / "vauxr.pid",
        log_file=state_dir / "vauxr.log",
    )


def apply_service_path_defaults(
    env: MutableMapping[str, str] | None = None,
    *,
    home: Path | None = None,
) -> ServicePaths:
    """Bind resolved ServicePaths defaults into env when VAUXR_* path vars are unset.

    Explicit VAUXR_DATA_DIR, VAUXR_CONFIG_DIR, and VAUXR_CONFIG_FILE overrides
    are preserved untouched.
    """
    target: MutableMapping[str, str] = os.environ if env is None else env
    paths = resolve_paths(target, home=home)
    if not target.get("VAUXR_DATA_DIR", "").strip():
        target["VAUXR_DATA_DIR"] = str(paths.data_dir)
    if not target.get("VAUXR_CONFIG_FILE", "").strip() and not target.get("VAUXR_CONFIG_DIR", "").strip():
        target["VAUXR_CONFIG_DIR"] = str(paths.config_dir)
    return paths


def build_service_env(
    paths: ServicePaths,
    base_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build the environment variables persisted into a background service definition."""
    source = os.environ if base_env is None else base_env
    result: dict[str, str] = {}
    for key, value in source.items():
        if key in _PASSTHROUGH_KEYS or key.startswith(_PASSTHROUGH_PREFIXES):
            result[key] = value
    result["VAUXR_CONFIG_DIR"] = str(paths.config_dir)
    result["VAUXR_DATA_DIR"] = str(paths.data_dir)
    if source.get("VAUXR_CONFIG_FILE", "").strip() or paths.config_file.name != "config.json":
        result["VAUXR_CONFIG_FILE"] = str(paths.config_file)
    return result


def launchd_plist_path(home: Path | None = None) -> Path:
    user_home = Path.home() if home is None else home
    return user_home / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"


def systemd_unit_path(
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    source = os.environ if env is None else env
    user_home = Path.home() if home is None else home
    config_root = _xdg_dir(source, "XDG_CONFIG_HOME", user_home / ".config")
    return config_root / "systemd" / "user" / SYSTEMD_UNIT_NAME


def render_launchd_plist(
    paths: ServicePaths,
    command: Sequence[str],
    service_env: Mapping[str, str],
) -> bytes:
    """Render a macOS LaunchAgent property list for Vauxr."""
    payload: dict[str, object] = {
        "Label": LAUNCHD_LABEL,
        "ProgramArguments": list(command),
        "WorkingDirectory": str(paths.data_dir),
        "EnvironmentVariables": dict(sorted(service_env.items())),
        "RunAtLoad": True,
        "KeepAlive": True,
        "StandardOutPath": str(paths.log_file),
        "StandardErrorPath": str(paths.log_file),
    }
    return plistlib.dumps(payload, fmt=plistlib.FMT_XML, sort_keys=True)


def _systemd_escape(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return f'"{escaped}"'


def render_systemd_unit(
    paths: ServicePaths,
    command: Sequence[str],
    service_env: Mapping[str, str],
) -> str:
    """Render a Linux systemd --user unit file for Vauxr."""
    exec_start = " ".join(_systemd_escape(part) for part in command)
    env_lines = [
        f"Environment={_systemd_escape(f'{key}={value}')}"
        for key, value in sorted(service_env.items())
    ]
    lines = [
        "[Unit]",
        "Description=Vauxr Voice Gateway",
        "After=network-online.target",
        "Wants=network-online.target",
        "",
        "[Service]",
        "Type=simple",
        f"ExecStart={exec_start}",
        f"WorkingDirectory={_systemd_escape(str(paths.data_dir))}",
        *env_lines,
        "Restart=on-failure",
        "RestartSec=3",
        "",
        "[Install]",
        "WantedBy=default.target",
        "",
    ]
    return "\n".join(lines)


def is_systemd_user_active(
    runner: CommandRunner = _default_runner,
    which: Callable[[str], str | None] = shutil.which,
) -> bool:
    """Return True when systemd --user is available and reachable in this session."""
    if which("systemctl") is None:
        return False
    res = runner(["systemctl", "--user", "show-environment"], 2.0)
    return res.returncode == 0


def is_linger_enabled(
    user: str | None = None,
    *,
    linger_dir: Path = Path("/var/lib/systemd/linger"),
    runner: CommandRunner = _default_runner,
    which: Callable[[str], str | None] = shutil.which,
) -> bool:
    """Detect whether systemd user lingering is enabled for the current user."""
    username = user or getpass.getuser()
    if (linger_dir / username).exists():
        return True
    if which("loginctl") is None:
        return False
    res = runner(["loginctl", "show-user", username, "-p", "Linger", "--value"], 2.0)
    return res.returncode == 0 and res.stdout.strip().lower() == "yes"


def detect_backend(
    *,
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
    runner: CommandRunner = _default_runner,
    which: Callable[[str], str | None] = shutil.which,
) -> BackendKind:
    """Select the active service manager tier for this host."""
    source = os.environ if env is None else env
    override = source.get("VAUXR_SERVICE_BACKEND", "").strip().lower()
    if override in ("launchd", "systemd", "daemon"):
        return override  # type: ignore[return-value]
    plat = sys.platform if platform is None else platform
    if plat == "darwin":
        return "launchd"
    if plat.startswith("linux") and is_systemd_user_active(runner=runner, which=which):
        return "systemd"
    return "daemon"


def _is_zombie_process(pid: int) -> bool:
    stat_path = Path(f"/proc/{pid}/stat")
    if not stat_path.exists():
        return False
    try:
        content = stat_path.read_text(encoding="utf-8")
        # Format: "<pid> (<comm>) <state> ..."
        rparen = content.rfind(")")
        if rparen != -1 and rparen + 2 < len(content):
            return content[rparen + 2] == "Z"
    except OSError:
        return False
    return False


def is_pid_alive(pid: int) -> bool:
    """Return True if a live, non-zombie process exists with the given PID."""
    if pid <= 0:
        return False
    if _is_zombie_process(pid):
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return not _is_zombie_process(pid)


def _read_pid(pid_file: Path) -> int | None:
    if not pid_file.exists():
        return None
    try:
        raw = pid_file.read_text(encoding="utf-8").strip()
        pid = int(raw)
        return pid if pid > 0 else None
    except (OSError, ValueError):
        return None


def _remove_file_quietly(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _parse_launchd_status(stdout: str) -> tuple[bool, int | None]:
    running = False
    pid: int | None = None
    for line in stdout.splitlines():
        stripped = line.strip()
        if stripped.startswith("state ="):
            state = stripped.split("=", 1)[1].strip().lower()
            if state == "running":
                running = True
        elif stripped.startswith("pid ="):
            raw_pid = stripped.split("=", 1)[1].strip()
            if raw_pid.isdigit():
                pid = int(raw_pid)
                running = True
    return running, pid


def _parse_systemd_status(stdout: str) -> tuple[bool, int | None, str]:
    props: dict[str, str] = {}
    for line in stdout.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            props[key.strip()] = value.strip()
    active_state = props.get("ActiveState", "")
    raw_pid = props.get("MainPID", "")
    pid = int(raw_pid) if raw_pid.isdigit() and int(raw_pid) > 0 else None
    running = active_state in ("active", "activating")
    return running, pid, active_state


class ServiceManager:
    """Manage the Vauxr background service across launchd, systemd --user, and daemon."""

    def __init__(
        self,
        *,
        paths: ServicePaths | None = None,
        backend: BackendKind | None = None,
        env: Mapping[str, str] | None = None,
        home: Path | None = None,
        command: Sequence[str] | None = None,
        runner: CommandRunner = _default_runner,
        which: Callable[[str], str | None] = shutil.which,
    ) -> None:
        self.env: dict[str, str] = dict(os.environ if env is None else env)
        self.home: Path = Path.home() if home is None else home
        self.paths: ServicePaths = paths if paths is not None else resolve_paths(self.env, self.home)
        self.runner: CommandRunner = runner
        self.which: Callable[[str], str | None] = which
        self.backend: BackendKind = (
            backend
            if backend is not None
            else detect_backend(env=self.env, runner=runner, which=which)
        )
        self.command: tuple[str, ...] = (
            tuple(command) if command is not None else (sys.executable, "-m", "vauxr")
        )

    def _service_env(self) -> dict[str, str]:
        return build_service_env(self.paths, self.env)

    def start(self) -> ServiceStatus:
        """Install (if applicable) and start the background service."""
        self.paths.data_dir.mkdir(parents=True, exist_ok=True)
        self.paths.state_dir.mkdir(parents=True, exist_ok=True)
        if self.backend == "launchd":
            return self._start_launchd()
        if self.backend == "systemd":
            return self._start_systemd()
        return self._start_daemon()

    def stop(self, *, timeout: float = 5.0) -> bool:
        """Stop the background service cleanly. Returns True if it was running."""
        if self.backend == "launchd":
            return self._stop_launchd()
        if self.backend == "systemd":
            return self._stop_systemd()
        return self._stop_daemon(timeout=timeout)

    def status(self) -> ServiceStatus:
        """Inspect current service status without mutating running state."""
        if self.backend == "launchd":
            return self._status_launchd()
        if self.backend == "systemd":
            return self._status_systemd()
        return self._status_daemon()

    def read_logs(
        self,
        *,
        lines: int = 50,
        follow: bool = False,
        level: str | None = None,
        stream: TextIO | None = None,
    ) -> int:
        """Print or follow service logs, optionally filtering by minimum log level."""
        out = sys.stdout if stream is None else stream
        line_filter = _LogLevelFilter(level) if level is not None else None
        if self.backend == "systemd":
            return self._read_systemd_logs(
                lines=lines, follow=follow, line_filter=line_filter, stream=out
            )
        return self._read_file_logs(
            lines=lines, follow=follow, line_filter=line_filter, stream=out
        )

    def _read_systemd_logs(
        self,
        *,
        lines: int,
        follow: bool,
        line_filter: _LogLevelFilter | None,
        stream: TextIO,
    ) -> int:
        cmd = [
            "journalctl",
            "--user",
            "-u",
            SYSTEMD_UNIT_NAME,
            "--no-pager",
        ]
        if line_filter is None:
            cmd.extend(["-n", str(max(1, lines))])
            if follow:
                cmd.append("--follow")
            try:
                completed = subprocess.run(cmd, check=False)
                return completed.returncode
            except KeyboardInterrupt:
                return 0
            except OSError as exc:
                print(f"Failed to run journalctl: {exc}", file=sys.stderr)
                return 1

        if follow:
            cmd.extend(["-n", str(max(1, lines)), "--follow"])
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=None,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except OSError as exc:
            print(f"Failed to run journalctl: {exc}", file=sys.stderr)
            return 1

        assert proc.stdout is not None
        try:
            if follow:
                for line in proc.stdout:
                    if line_filter.accept(line):
                        stream.write(line)
                        stream.flush()
            else:
                tail: deque[str] = deque(maxlen=max(1, lines))
                for line in proc.stdout:
                    if line_filter.accept(line):
                        tail.append(line)
                stream.writelines(tail)
                stream.flush()
            return proc.wait()
        except KeyboardInterrupt:
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
            return 0

    # --- launchd backend ---

    def _launchd_domain(self) -> str:
        return f"gui/{os.getuid()}"

    def _wait_for_launchd_exit(
        self, prev_status: ServiceStatus, *, timeout: float = 5.0,
    ) -> None:
        if not prev_status.running:
            return
        deadline = time.monotonic() + max(0.1, timeout)
        while time.monotonic() < deadline:
            if prev_status.pid is not None:
                if not is_pid_alive(prev_status.pid):
                    return
            elif not self._status_launchd().running:
                return
            time.sleep(0.05)

    def _start_launchd(self) -> ServiceStatus:
        prev_status = self._status_launchd()
        plist = launchd_plist_path(self.home)
        plist.parent.mkdir(parents=True, exist_ok=True)
        plist.write_bytes(render_launchd_plist(self.paths, self.command, self._service_env()))
        domain = self._launchd_domain()
        target = f"{domain}/{LAUNCHD_LABEL}"
        bootout_res = self.runner(["launchctl", "bootout", target], 5.0)
        if bootout_res.returncode == 0:
            self._wait_for_launchd_exit(prev_status)
        res = self.runner(["launchctl", "bootstrap", domain, str(plist)], 10.0)
        if res.returncode != 0:
            fallback = self.runner(["launchctl", "load", "-w", str(plist)], 10.0)
            if fallback.returncode != 0:
                detail = (res.stderr or fallback.stderr).strip()
                raise RuntimeError(f"launchd start failed: {detail}")
        # RunAtLoad already starts the job. kickstart -k can kill that first process.
        return self._status_launchd()

    def _stop_launchd(self) -> bool:
        prev_status = self._status_launchd()
        plist = launchd_plist_path(self.home)
        target = f"{self._launchd_domain()}/{LAUNCHD_LABEL}"
        res = self.runner(["launchctl", "bootout", target], 10.0)
        if res.returncode != 0 and plist.exists():
            res = self.runner(["launchctl", "unload", str(plist)], 10.0)
        if res.returncode == 0:
            self._wait_for_launchd_exit(prev_status)
        return prev_status.running

    def _status_launchd(self) -> ServiceStatus:
        target = f"{self._launchd_domain()}/{LAUNCHD_LABEL}"
        res = self.runner(["launchctl", "print", target], 5.0)
        if res.returncode == 0:
            running, pid = _parse_launchd_status(res.stdout)
            return ServiceStatus(running=running, backend="launchd", pid=pid)
        return ServiceStatus(running=False, backend="launchd", pid=None)

    # --- systemd --user backend ---

    def _start_systemd(self) -> ServiceStatus:
        unit = systemd_unit_path(self.env, self.home)
        unit.parent.mkdir(parents=True, exist_ok=True)
        unit.write_text(
            render_systemd_unit(self.paths, self.command, self._service_env()),
            encoding="utf-8",
        )
        for cmd in (
            ["systemctl", "--user", "daemon-reload"],
            ["systemctl", "--user", "enable", SYSTEMD_UNIT_NAME],
            ["systemctl", "--user", "restart", SYSTEMD_UNIT_NAME],
        ):
            res = self.runner(cmd, 15.0)
            if res.returncode != 0:
                raise RuntimeError(f"{' '.join(cmd)} failed: {res.stderr.strip()}")
        return self._status_systemd()

    def _stop_systemd(self) -> bool:
        was_running = self._status_systemd().running
        res = self.runner(["systemctl", "--user", "stop", SYSTEMD_UNIT_NAME], 15.0)
        if res.returncode != 0 and was_running:
            raise RuntimeError(f"systemctl stop failed: {res.stderr.strip()}")
        return was_running

    def _status_systemd(self) -> ServiceStatus:
        res = self.runner(
            [
                "systemctl",
                "--user",
                "show",
                SYSTEMD_UNIT_NAME,
                "--property=ActiveState,MainPID,LoadState",
                "--no-pager",
            ],
            5.0,
        )
        if res.returncode != 0:
            return ServiceStatus(running=False, backend="systemd", pid=None)
        running, pid, detail = _parse_systemd_status(res.stdout)
        return ServiceStatus(running=running, backend="systemd", pid=pid, detail=detail)

    # --- fallback daemon backend ---

    def _start_daemon(self) -> ServiceStatus:
        current = self._status_daemon()
        if current.running:
            return current

        spawn_env = dict(self.env)
        spawn_env.update(self._service_env())
        self.paths.log_file.parent.mkdir(parents=True, exist_ok=True)
        with self.paths.log_file.open("ab") as log_handle:
            proc = subprocess.Popen(
                list(self.command),
                stdin=subprocess.DEVNULL,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                cwd=str(self.paths.data_dir),
                env=spawn_env,
                start_new_session=True,
                close_fds=True,
            )
        self.paths.pid_file.write_text(f"{proc.pid}\n", encoding="utf-8")
        return ServiceStatus(running=True, backend="daemon", pid=proc.pid)

    def _stop_daemon(self, *, timeout: float = 5.0) -> bool:
        pid = _read_pid(self.paths.pid_file)
        if pid is None:
            _remove_file_quietly(self.paths.pid_file)
            return False
        if not is_pid_alive(pid):
            _remove_file_quietly(self.paths.pid_file)
            return False

        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            _remove_file_quietly(self.paths.pid_file)
            return False

        deadline = time.monotonic() + max(0.1, timeout)
        while time.monotonic() < deadline:
            if not is_pid_alive(pid):
                _remove_file_quietly(self.paths.pid_file)
                return True
            time.sleep(0.05)

        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        for _ in range(20):
            if not is_pid_alive(pid):
                break
            time.sleep(0.05)
        _remove_file_quietly(self.paths.pid_file)
        return True

    def _status_daemon(self) -> ServiceStatus:
        pid = _read_pid(self.paths.pid_file)
        if pid is None:
            if self.paths.pid_file.exists():
                _remove_file_quietly(self.paths.pid_file)
            return ServiceStatus(running=False, backend="daemon", pid=None)
        if not is_pid_alive(pid):
            _remove_file_quietly(self.paths.pid_file)
            return ServiceStatus(running=False, backend="daemon", pid=None, detail="stale pid cleaned")
        return ServiceStatus(running=True, backend="daemon", pid=pid)

    def _read_file_logs(
        self,
        *,
        lines: int,
        follow: bool,
        line_filter: _LogLevelFilter | None = None,
        stream: TextIO,
    ) -> int:
        if not self.paths.log_file.exists():
            if not follow:
                print(f"No log file yet at {self.paths.log_file}", file=stream)
                return 0
            self.paths.log_file.parent.mkdir(parents=True, exist_ok=True)
            self.paths.log_file.touch(exist_ok=True)

        with self.paths.log_file.open("r", encoding="utf-8", errors="replace") as handle:
            tail: deque[str] = deque(maxlen=max(1, lines))
            for line in handle:
                if line_filter is None or line_filter.accept(line):
                    tail.append(line)
            stream.writelines(tail)
            stream.flush()
            if not follow:
                return 0
            try:
                while True:
                    chunk = handle.readline()
                    if chunk:
                        if line_filter is None or line_filter.accept(chunk):
                            stream.write(chunk)
                            stream.flush()
                    else:
                        time.sleep(0.2)
            except KeyboardInterrupt:
                return 0
