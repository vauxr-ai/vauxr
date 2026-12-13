"""Cached 24-hour PyPI update check helper for interactive CLI commands."""

from __future__ import annotations

import importlib.metadata
import json
import os
import re
import sys
import time
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from vauxr.config_files import write_json

PYPI_URL = "https://pypi.org/pypi/vauxr/json"
UPDATE_CHECK_TTL_SECONDS = 86400
UPDATE_CHECK_TIMEOUT_SECONDS = 1.5
UPDATE_CHECK_FILENAME = "update-check.json"

_TRUTHY_VALUES = frozenset({"1", "true", "yes"})
_FALLBACK_VERSION_RE = re.compile(
    r"^v?(?:(?P<epoch>\d+)!)?"
    r"(?P<release>\d+(?:\.\d+)*)"
    r"(?:[._-]?(?P<pre_tag>a|alpha|b|beta|c|rc|pre|preview)[._-]?(?P<pre_num>\d*))?"
    r"(?:[._-]?(?P<post_tag>post)[._-]?(?P<post_num>\d*))?"
    r"(?:[._-]?(?P<dev_tag>dev)[._-]?(?P<dev_num>\d*))?"
    r"(?:\+.*)?$",
    re.IGNORECASE,
)
_PRE_TAG_ORDER = {
    "a": 0,
    "alpha": 0,
    "b": 1,
    "beta": 1,
    "c": 2,
    "rc": 2,
    "pre": 2,
    "preview": 2,
}


@dataclass(frozen=True)
class UpdateInfo:
    """Available newer release discovered on PyPI."""

    current_version: str
    latest_version: str


def _is_truthy(value: str | None) -> bool:
    return bool(value and value.strip().lower() in _TRUTHY_VALUES)


def should_check_for_updates(
    *,
    stream: TextIO | None = None,
    env: Mapping[str, str] | None = None,
    json_output: bool = False,
) -> bool:
    """Return True only for interactive non-JSON, non-CI, non-suppressed sessions."""
    if json_output:
        return False
    source = os.environ if env is None else env
    if _is_truthy(source.get("VAUXR_NO_UPDATE_CHECK")):
        return False
    if _is_truthy(source.get("CI")):
        return False
    target = sys.stdout if stream is None else stream
    return bool(getattr(target, "isatty", lambda: False)())


def get_installed_version() -> str | None:
    """Return the installed vauxr distribution version, or None if unavailable."""
    try:
        return importlib.metadata.version("vauxr")
    except importlib.metadata.PackageNotFoundError:
        return None


def _parse_version_fallback(
    raw: str,
) -> tuple[int, tuple[int, ...], tuple[int, ...], tuple[int, int], tuple[int, int]] | None:
    match = _FALLBACK_VERSION_RE.match(raw.strip())
    if match is None:
        return None
    epoch = int(match.group("epoch") or 0)
    release_parts = [int(part) for part in match.group("release").split(".")]
    while len(release_parts) > 1 and release_parts[-1] == 0:
        release_parts.pop()
    release = tuple(release_parts)

    pre_tag = match.group("pre_tag")
    dev_tag = match.group("dev_tag")
    post_tag = match.group("post_tag")

    if pre_tag is not None:
        pre_rank: tuple[int, ...] = (
            0,
            _PRE_TAG_ORDER[pre_tag.lower()],
            int(match.group("pre_num") or 0),
        )
    elif dev_tag is not None and post_tag is None:
        pre_rank = (-1, 0, 0)
    else:
        pre_rank = (1, 0, 0)

    post_rank = (1, int(match.group("post_num") or 0)) if post_tag is not None else (0, 0)
    dev_rank = (0, int(match.group("dev_num") or 0)) if dev_tag is not None else (1, 0)
    return (epoch, release, pre_rank, post_rank, dev_rank)


def is_newer_version(current: str, latest: str) -> bool:
    """Return True when latest is strictly greater than current under PEP 440 / CalVer."""
    try:
        from packaging.version import InvalidVersion, Version
    except ImportError:
        parsed_current = _parse_version_fallback(current)
        parsed_latest = _parse_version_fallback(latest)
        if parsed_current is None or parsed_latest is None:
            return False
        return parsed_latest > parsed_current

    try:
        return Version(latest) > Version(current)
    except InvalidVersion:
        return False


def fetch_latest_pypi_version(
    url: str = PYPI_URL,
    *,
    timeout: float = UPDATE_CHECK_TIMEOUT_SECONDS,
) -> str | None:
    """Query PyPI JSON metadata with a short timeout; fail silently on any error."""
    req = urllib.request.Request(url, method="GET", headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    info = payload.get("info")
    if not isinstance(info, dict):
        return None
    version = info.get("version")
    if isinstance(version, str) and version.strip():
        return version.strip()
    return None


def _read_cached_version(
    cache_path: Path,
    *,
    now: float,
    ttl_seconds: float,
) -> str | None:
    try:
        if not cache_path.is_file():
            return None
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(raw, dict):
        return None
    checked_at = raw.get("checked_at")
    latest_version = raw.get("latest_version")
    if isinstance(checked_at, bool) or not isinstance(checked_at, (int, float)):
        return None
    if not isinstance(latest_version, str) or not latest_version.strip():
        return None
    if (now - float(checked_at)) < ttl_seconds:
        return latest_version.strip()
    return None


def _write_cached_version(
    cache_path: Path,
    *,
    checked_at: float,
    latest_version: str,
) -> None:
    try:
        write_json(
            cache_path,
            {
                "checked_at": checked_at,
                "latest_version": latest_version,
            },
        )
    except Exception:
        pass


def check_for_update(
    state_dir: Path,
    *,
    current_version: str | None = None,
    now: float | None = None,
    ttl_seconds: float = UPDATE_CHECK_TTL_SECONDS,
    timeout: float = UPDATE_CHECK_TIMEOUT_SECONDS,
    fetcher: Callable[[float], str | None] | None = None,
) -> UpdateInfo | None:
    """Return UpdateInfo when a newer version is available on PyPI, using a 24h cache."""
    current = get_installed_version() if current_version is None else current_version
    if not current:
        return None

    current_time = time.time() if now is None else now
    cache_path = state_dir / UPDATE_CHECK_FILENAME
    latest = _read_cached_version(cache_path, now=current_time, ttl_seconds=ttl_seconds)

    if latest is None:
        fetch = (lambda t: fetch_latest_pypi_version(timeout=t)) if fetcher is None else fetcher
        try:
            latest = fetch(timeout)
        except Exception:
            latest = None
        if isinstance(latest, str) and latest.strip():
            latest = latest.strip()
            _write_cached_version(cache_path, checked_at=current_time, latest_version=latest)
        else:
            latest = None

    if latest and is_newer_version(current, latest):
        return UpdateInfo(current_version=current, latest_version=latest)
    return None
