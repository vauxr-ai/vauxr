"""Persistent store for Vauxr humans and L2-normalized voiceprint embeddings.

Stored atomically in `<VAUXR_DATA_DIR>/humans.json`. Raw enrollment audio is
never written to disk; only unit-normalized embedding vectors are persisted.
If `humans.json` does not exist yet while legacy `users.json` exists, it is
migrated transparently on load.
"""

from __future__ import annotations

import logging
import math
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from vauxr.config import get_config
from vauxr.config_files import invalid, read_json, update_json, write_json
from vauxr.humans import avatars

log = logging.getLogger("vauxr.humans.store")

MAX_NAME_LENGTH = 200
MAX_SAMPLES_PER_HUMAN = 10


@dataclass(frozen=True)
class Human:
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


_humans: list[Human] = []
_loaded = False
_directory: Path | None = None


def _path() -> Path:
    return Path(get_config().data_dir) / "humans.json"


def _legacy_path() -> Path:
    return Path(get_config().data_dir) / "users.json"


def _validate_name(name: object) -> str:
    if not isinstance(name, str):
        raise ValueError("Name must be a string")
    cleaned = name.strip()
    if not cleaned:
        raise ValueError("Name is required")
    if len(cleaned) > MAX_NAME_LENGTH:
        raise ValueError(f"Name must be at most {MAX_NAME_LENGTH} characters")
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


def _decode_rows(rows: object, path: Path, section: str) -> list[Human]:
    if not isinstance(rows, list):
        raise invalid(path, section, "expected an array")
    humans: list[Human] = []
    seen_ids: set[str] = set()
    for index, row in enumerate(rows):
        field_name = f"{section}[{index}]"
        if (
            not isinstance(row, dict)
            or not {"id", "name", "created_at"} <= row.keys()
            or row.keys() - {"id", "name", "created_at", "voiceprints"}
        ):
            raise invalid(path, field_name, "expected id, name, created_at and optional voiceprints")
        hid = row["id"]
        name = row["name"]
        created_at = row["created_at"]
        if (
            not isinstance(hid, str)
            or not hid
            or not isinstance(name, str)
            or not name.strip()
            or not isinstance(created_at, str)
            or not created_at
        ):
            raise invalid(path, field_name, "expected nonempty strings for id, name and created_at")
        if hid in seen_ids:
            raise invalid(path, field_name, "human IDs must be unique")
        seen_ids.add(hid)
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
        humans.append(Human(id=hid, name=name.strip(), created_at=created_at, voiceprints=tuple(vps)))
    return humans


def _decode(data: object, path: Path) -> list[Human]:
    if not data:
        return []
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
        raise invalid(path, "$", "expected version 1 and humans array")
    keys = set(data)
    if keys == {"version", "humans"}:
        return _decode_rows(data["humans"], path, "humans")
    if keys == {"version", "users"}:
        return _decode_rows(data["users"], path, "users")
    raise invalid(path, "$", "expected version 1 and humans array")


def _encode(humans: list[Human]) -> dict[str, object]:
    return {
        "version": 1,
        "humans": [
            {
                "id": h.id,
                "name": h.name,
                "created_at": h.created_at,
                "voiceprints": [list(vec) for vec in h.voiceprints],
            }
            for h in humans
        ],
    }


def _migrate_legacy_if_needed() -> None:
    target = _path()
    legacy = _legacy_path()
    if not target.exists() and legacy.exists():
        data = read_json(legacy)
        migrated = _decode(data, legacy)
        write_json(target, _encode(migrated))
        avatars.migrate_legacy_avatars()
        log.info("Migrated %d human profile(s) from legacy store to %s", len(migrated), target)


def _ensure_loaded() -> None:
    target = _path()
    if not _loaded or _directory != target.parent:
        load()


def load() -> list[Human]:
    global _humans, _loaded, _directory
    _migrate_legacy_if_needed()
    target = _path()
    if target.exists():
        data = read_json(target)
        _humans = _decode(data, target)
    else:
        _humans = []
    _loaded = True
    _directory = target.parent
    return list(_humans)


def reset_for_tests() -> None:
    global _humans, _loaded, _directory
    _humans = []
    _loaded = False
    _directory = None


def get_all() -> list[Human]:
    _ensure_loaded()
    return list(_humans)


def has_enrolled_humans() -> bool:
    _ensure_loaded()
    return any(h.has_voiceprint for h in _humans)


def get_by_id(human_id: str) -> Human | None:
    _ensure_loaded()
    for h in _humans:
        if h.id == human_id:
            return h
    return None


def public_dict(human: Human) -> dict[str, object]:
    return {
        "id": human.id,
        "name": human.name,
        "created_at": human.created_at,
        "has_voiceprint": human.has_voiceprint,
        "sample_count": human.sample_count,
        **avatars.metadata(human.id),
    }


def create(name: str) -> Human:
    _migrate_legacy_if_needed()
    cleaned = _validate_name(name)
    target = _path()
    new_human = Human(
        id=f"hum_{secrets.token_hex(8)}",
        name=cleaned,
        created_at=datetime.now(tz=UTC).isoformat().replace("+00:00", "Z"),
    )

    def change(current: dict[str, object]) -> dict[str, object]:
        humans = _decode(current, target)
        humans.append(new_human)
        return _encode(humans)

    committed = update_json(target, change)
    global _humans, _loaded, _directory
    _humans = _decode(committed, target)
    _loaded = True
    _directory = target.parent
    return new_human


def rename(human_id: str, name: str) -> Human | None:
    _migrate_legacy_if_needed()
    cleaned = _validate_name(name)
    target = _path()
    updated: list[Human] = []

    def change(current: dict[str, object]) -> dict[str, object]:
        humans = _decode(current, target)
        found = False
        out: list[Human] = []
        for h in humans:
            if h.id == human_id:
                found = True
                nh = Human(id=h.id, name=cleaned, created_at=h.created_at, voiceprints=h.voiceprints)
                updated.append(nh)
                out.append(nh)
            else:
                out.append(h)
        if not found:
            return current if current else _encode(humans)
        return _encode(out)

    committed = update_json(target, change)
    global _humans, _loaded, _directory
    _humans = _decode(committed, target)
    _loaded = True
    _directory = target.parent
    return updated[0] if updated else None


def remove(human_id: str) -> bool:
    _migrate_legacy_if_needed()
    target = _path()
    removed = [False]

    def change(current: dict[str, object]) -> dict[str, object]:
        humans = _decode(current, target)
        remaining = [h for h in humans if h.id != human_id]
        if len(remaining) == len(humans):
            return current if current else _encode(humans)
        removed[0] = True
        return _encode(remaining)

    committed = update_json(target, change)
    global _humans, _loaded, _directory
    _humans = _decode(committed, target)
    _loaded = True
    _directory = target.parent
    if removed[0]:
        avatars.remove(human_id)
    return removed[0]


def set_voiceprints(human_id: str, embeddings: list[list[float]], *, replace: bool = True) -> Human | None:
    _migrate_legacy_if_needed()
    normalized = [_normalize_vector(vec) for vec in embeddings]
    if not normalized:
        raise ValueError("At least one embedding vector is required")
    target = _path()
    updated: list[Human] = []

    def change(current: dict[str, object]) -> dict[str, object]:
        humans = _decode(current, target)
        found = False
        out: list[Human] = []
        for h in humans:
            if h.id == human_id:
                found = True
                combined = list(normalized) if replace else list(h.voiceprints) + list(normalized)
                if len(combined) > MAX_SAMPLES_PER_HUMAN:
                    combined = combined[-MAX_SAMPLES_PER_HUMAN:]
                nh = Human(
                    id=h.id,
                    name=h.name,
                    created_at=h.created_at,
                    voiceprints=tuple(combined),
                )
                updated.append(nh)
                out.append(nh)
            else:
                out.append(h)
        if not found:
            return current if current else _encode(humans)
        return _encode(out)

    committed = update_json(target, change)
    global _humans, _loaded, _directory
    _humans = _decode(committed, target)
    _loaded = True
    _directory = target.parent
    return updated[0] if updated else None


def clear_voiceprints(human_id: str) -> Human | None:
    _migrate_legacy_if_needed()
    target = _path()
    updated: list[Human] = []

    def change(current: dict[str, object]) -> dict[str, object]:
        humans = _decode(current, target)
        found = False
        out: list[Human] = []
        for h in humans:
            if h.id == human_id:
                found = True
                nh = Human(id=h.id, name=h.name, created_at=h.created_at, voiceprints=())
                updated.append(nh)
                out.append(nh)
            else:
                out.append(h)
        if not found:
            return current if current else _encode(humans)
        return _encode(out)

    committed = update_json(target, change)
    global _humans, _loaded, _directory
    _humans = _decode(committed, target)
    _loaded = True
    _directory = target.parent
    return updated[0] if updated else None


class HumansStore:
    """Namespace facade over the persistent humans.json store."""

    load = staticmethod(load)
    get_all = staticmethod(get_all)
    has_enrolled_humans = staticmethod(has_enrolled_humans)
    get_by_id = staticmethod(get_by_id)
    public_dict = staticmethod(public_dict)
    create = staticmethod(create)
    rename = staticmethod(rename)
    remove = staticmethod(remove)
    set_voiceprints = staticmethod(set_voiceprints)
    clear_voiceprints = staticmethod(clear_voiceprints)
    reset_for_tests = staticmethod(reset_for_tests)
