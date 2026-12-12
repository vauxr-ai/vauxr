"""Persistent store for Vauxr users and L2-normalized voiceprint embeddings.

Stored atomically in `<VAUXR_DATA_DIR>/users.json`. Raw enrollment audio is
never written to disk; only unit-normalized embedding vectors are persisted.
"""

from __future__ import annotations

import math
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from vauxr.config import get_config
from vauxr.config_files import invalid, read_json, update_json
from vauxr.users import avatars

MAX_NAME_LENGTH = 200
MAX_SAMPLES_PER_USER = 10


@dataclass(frozen=True)
class User:
    id: str
    name: str
    created_at: str
    voiceprints: tuple[tuple[float, ...], ...] = field(default_factory=tuple)

    @property
    def has_voiceprint(self) -> bool:
        return len(self.voiceprints) > 0

    @property
    def sample_count(self) -> int:
        return len(self.voiceprints)


_users: list[User] = []
_loaded = False
_directory: Path | None = None


def _path() -> Path:
    return Path(get_config().data_dir) / "users.json"


def _validate_name(name: object) -> str:
    if not isinstance(name, str):
        raise ValueError("User name must be a string")
    cleaned = name.strip()
    if not cleaned:
        raise ValueError("User name is required")
    if len(cleaned) > MAX_NAME_LENGTH:
        raise ValueError(f"User name must be at most {MAX_NAME_LENGTH} characters")
    return cleaned


def _normalize_vector(raw: object) -> tuple[float, ...]:
    if not isinstance(raw, (list, tuple)) or not raw:
        raise ValueError("Embedding vector must be a nonempty sequence of finite numbers")
    vals: list[float] = []
    norm_sq = 0.0
    for item in raw:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise ValueError("Embedding vector must contain only numbers")
        val = float(item)
        if not math.isfinite(val):
            raise ValueError("Embedding vector values must be finite")
        vals.append(val)
        norm_sq += val * val
    if norm_sq <= 0.0:
        raise ValueError("Embedding vector must have non-zero norm")
    inv_norm = 1.0 / math.sqrt(norm_sq)
    return tuple(v * inv_norm for v in vals)


def _decode(data: object, path: Path) -> list[User]:
    if not data:
        return []
    if (
        not isinstance(data, dict)
        or set(data) != {"version", "users"}
        or type(data["version"]) is not int
        or data["version"] != 1
        or not isinstance(data["users"], list)
    ):
        raise invalid(path, "$", "expected version 1 and users array")
    users: list[User] = []
    seen_ids: set[str] = set()
    for index, row in enumerate(data["users"]):
        field_name = f"users[{index}]"
        if (
            not isinstance(row, dict)
            or not {"id", "name", "created_at"} <= row.keys()
            or row.keys() - {"id", "name", "created_at", "voiceprints"}
        ):
            raise invalid(path, field_name, "expected id, name, created_at and optional voiceprints")
        uid = row["id"]
        name = row["name"]
        created_at = row["created_at"]
        if (
            not isinstance(uid, str)
            or not uid
            or not isinstance(name, str)
            or not name.strip()
            or not isinstance(created_at, str)
            or not created_at
        ):
            raise invalid(path, field_name, "expected nonempty strings for id, name and created_at")
        if uid in seen_ids:
            raise invalid(path, field_name, "user IDs must be unique")
        seen_ids.add(uid)
        raw_vps = row.get("voiceprints", [])
        if not isinstance(raw_vps, list):
            raise invalid(path, f"{field_name}.voiceprints", "expected an array of embedding vectors")
        vps: list[tuple[float, ...]] = []
        for vp in raw_vps:
            try:
                vps.append(_normalize_vector(vp))
            except ValueError:
                raise invalid(
                    path, f"{field_name}.voiceprints", "expected finite non-zero numeric vectors"
                ) from None
        users.append(User(id=uid, name=name.strip(), created_at=created_at, voiceprints=tuple(vps)))
    return users


def _encode(users: list[User]) -> dict[str, object]:
    return {
        "version": 1,
        "users": [
            {
                "id": u.id,
                "name": u.name,
                "created_at": u.created_at,
                "voiceprints": [list(vec) for vec in u.voiceprints],
            }
            for u in users
        ],
    }


def _ensure_loaded() -> None:
    target = _path()
    if not _loaded or _directory != target.parent:
        load()


def load() -> list[User]:
    global _users, _loaded, _directory
    target = _path()
    if target.exists():
        data = read_json(target)
        _users = _decode(data, target)
    else:
        _users = []
    _loaded = True
    _directory = target.parent
    return list(_users)


def reset_for_tests() -> None:
    global _users, _loaded, _directory
    _users = []
    _loaded = False
    _directory = None


def get_all() -> list[User]:
    _ensure_loaded()
    return list(_users)


def get_by_id(user_id: str) -> User | None:
    _ensure_loaded()
    for u in _users:
        if u.id == user_id:
            return u
    return None


def public_dict(user: User) -> dict[str, object]:
    return {
        "id": user.id,
        "name": user.name,
        "created_at": user.created_at,
        "has_voiceprint": user.has_voiceprint,
        "sample_count": user.sample_count,
        **avatars.metadata(user.id),
    }


def create(name: str) -> User:
    cleaned = _validate_name(name)
    target = _path()
    new_user = User(
        id=f"usr_{secrets.token_hex(8)}",
        name=cleaned,
        created_at=datetime.now(tz=UTC).isoformat().replace("+00:00", "Z"),
    )

    def change(current: dict[str, object]) -> dict[str, object]:
        users = _decode(current, target)
        users.append(new_user)
        return _encode(users)

    committed = update_json(target, change)
    global _users, _loaded, _directory
    _users = _decode(committed, target)
    _loaded = True
    _directory = target.parent
    return new_user


def rename(user_id: str, name: str) -> User | None:
    cleaned = _validate_name(name)
    target = _path()
    updated: list[User] = []

    def change(current: dict[str, object]) -> dict[str, object]:
        users = _decode(current, target)
        found = False
        out: list[User] = []
        for u in users:
            if u.id == user_id:
                found = True
                nu = User(id=u.id, name=cleaned, created_at=u.created_at, voiceprints=u.voiceprints)
                updated.append(nu)
                out.append(nu)
            else:
                out.append(u)
        if not found:
            return current if current else _encode(users)
        return _encode(out)

    committed = update_json(target, change)
    global _users, _loaded, _directory
    _users = _decode(committed, target)
    _loaded = True
    _directory = target.parent
    return updated[0] if updated else None


def remove(user_id: str) -> bool:
    target = _path()
    removed = [False]

    def change(current: dict[str, object]) -> dict[str, object]:
        users = _decode(current, target)
        remaining = [u for u in users if u.id != user_id]
        if len(remaining) == len(users):
            return current if current else _encode(users)
        removed[0] = True
        return _encode(remaining)

    committed = update_json(target, change)
    global _users, _loaded, _directory
    _users = _decode(committed, target)
    _loaded = True
    _directory = target.parent
    if removed[0]:
        avatars.remove(user_id)
    return removed[0]


def set_voiceprints(user_id: str, embeddings: list[list[float]], *, replace: bool = True) -> User | None:
    normalized = [_normalize_vector(vec) for vec in embeddings]
    if not normalized:
        raise ValueError("At least one embedding vector is required")
    target = _path()
    updated: list[User] = []

    def change(current: dict[str, object]) -> dict[str, object]:
        users = _decode(current, target)
        found = False
        out: list[User] = []
        for u in users:
            if u.id == user_id:
                found = True
                combined = list(normalized) if replace else list(u.voiceprints) + list(normalized)
                if len(combined) > MAX_SAMPLES_PER_USER:
                    combined = combined[-MAX_SAMPLES_PER_USER:]
                nu = User(
                    id=u.id,
                    name=u.name,
                    created_at=u.created_at,
                    voiceprints=tuple(combined),
                )
                updated.append(nu)
                out.append(nu)
            else:
                out.append(u)
        if not found:
            return current if current else _encode(users)
        return _encode(out)

    committed = update_json(target, change)
    global _users, _loaded, _directory
    _users = _decode(committed, target)
    _loaded = True
    _directory = target.parent
    return updated[0] if updated else None


def clear_voiceprints(user_id: str) -> User | None:
    target = _path()
    updated: list[User] = []

    def change(current: dict[str, object]) -> dict[str, object]:
        users = _decode(current, target)
        found = False
        out: list[User] = []
        for u in users:
            if u.id == user_id:
                found = True
                nu = User(id=u.id, name=u.name, created_at=u.created_at, voiceprints=())
                updated.append(nu)
                out.append(nu)
            else:
                out.append(u)
        if not found:
            return current if current else _encode(users)
        return _encode(out)

    committed = update_json(target, change)
    global _users, _loaded, _directory
    _users = _decode(committed, target)
    _loaded = True
    _directory = target.parent
    return updated[0] if updated else None
