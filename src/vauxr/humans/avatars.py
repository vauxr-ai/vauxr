"""Bounded raster avatars for Vauxr humans."""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from urllib.parse import quote

from vauxr.agents.avatars import MAX_BYTES, normalize
from vauxr.config import get_config

__all__ = ["MAX_BYTES", "metadata", "migrate_legacy_avatars", "normalize", "path", "remove", "save"]


def _filename(human_id: str) -> str:
    return hashlib.sha256(human_id.encode()).hexdigest() + ".png"


def path(human_id: str) -> Path:
    return Path(get_config().data_dir) / "human-avatars" / _filename(human_id)


def _legacy_path(human_id: str) -> Path:
    return Path(get_config().data_dir) / "user-avatars" / _filename(human_id)


def migrate_legacy_avatars() -> None:
    """Copy legacy user-avatars PNGs into human-avatars if not already migrated."""
    legacy_dir = Path(get_config().data_dir) / "user-avatars"
    if not legacy_dir.is_dir():
        return
    target_dir = Path(get_config().data_dir) / "human-avatars"
    for src in legacy_dir.glob("*.png"):
        dest = target_dir / src.name
        if not dest.exists():
            try:
                target_dir.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(src.read_bytes())
            except OSError:
                pass


def _resolve_existing(human_id: str) -> Path | None:
    target = path(human_id)
    if target.exists():
        return target
    legacy = _legacy_path(human_id)
    if legacy.exists():
        try:
            save(human_id, legacy.read_bytes())
            return target
        except OSError:
            return legacy
    return None


def metadata(human_id: str) -> dict[str, str]:
    target = _resolve_existing(human_id)
    if target is None:
        return {}
    revision = hashlib.sha256(target.read_bytes()).hexdigest()
    return {
        "avatar_url": f"/api/humans/{quote(human_id, safe='')}/avatar",
        "avatar_revision": revision,
    }


def _sync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def save(human_id: str, data: bytes) -> None:
    target = path(human_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
            name = stream.name
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, target)
        _sync_directory(target.parent)
    finally:
        if name and os.path.exists(name):
            os.unlink(name)


def remove(human_id: str) -> None:
    for target in (path(human_id), _legacy_path(human_id)):
        if target.exists():
            target.unlink()
            _sync_directory(target.parent)
