"""Bounded raster avatars for Vauxr users."""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from urllib.parse import quote

from vauxr.agents.avatars import MAX_BYTES, normalize
from vauxr.config import get_config

__all__ = ["MAX_BYTES", "metadata", "normalize", "path", "remove", "save"]


def path(user_id: str) -> Path:
    return (
        Path(get_config().data_dir)
        / "user-avatars"
        / (hashlib.sha256(user_id.encode()).hexdigest() + ".png")
    )


def metadata(user_id: str) -> dict[str, str]:
    target = path(user_id)
    if not target.exists():
        return {}
    revision = hashlib.sha256(target.read_bytes()).hexdigest()
    return {
        "avatar_url": f"/api/users/{quote(user_id, safe='')}/avatar",
        "avatar_revision": revision,
    }


def _sync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def save(user_id: str, data: bytes) -> None:
    target = path(user_id)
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


def remove(user_id: str) -> None:
    target = path(user_id)
    if target.exists():
        target.unlink()
        _sync_directory(target.parent)
