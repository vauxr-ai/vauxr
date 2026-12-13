"""Shared credential, owner and enrollment snapshot (schema versions 1 through 5).

Only high-entropy generated bearer tokens are supported by this verifier schema.
No plaintext credentials, legacy-token imports, or automatic enrollment.
"""

import fcntl
import hashlib
import hmac
import json
import math
import os
import re
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path

from vauxr.auth.policy import Principal, Role
from vauxr.config_files import unique_object
from vauxr.provisioning.enrollment_schema import validate_enrollment
from vauxr.provisioning.integration_schema import validate_integration
from vauxr.provisioning.lifecycle_schema import has_capacity, validate_lifecycle

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")


def atomic_private_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".auth-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(payload, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


@dataclass(frozen=True)
class Credential:
    id: str
    role: Role
    subject: str
    verifier: str = field(repr=False)
    enabled: bool = True

    @property
    def generation(self) -> str:
        """Stable across reloads; never expose the authentication verifier itself."""
        return hashlib.sha256(b"vauxr:credential-generation:v1\0" + self.verifier.encode("ascii")).hexdigest()

    def __post_init__(self) -> None:
        if (
            not isinstance(self.role, Role)
            or not isinstance(self.id, str)
            or not _ID.fullmatch(self.id)
            or not isinstance(self.subject, str)
            or not _ID.fullmatch(self.subject)
            or type(self.enabled) is not bool
            or not isinstance(self.verifier, str)
            or not re.fullmatch(r"[0-9a-f]{64}", self.verifier)
        ):
            raise ValueError("Invalid credential schema")


def verifier(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def validate_owner_state(state: object) -> None:
    """Reject corrupt owner metadata before publishing any credential snapshot."""
    if state == {}:
        return  # Foundation v1, before owner startup migration.
    if not isinstance(state, dict):
        raise ValueError("Invalid owner state")  # noqa: TRY004
    required = {"version", "mode", "generation"}
    optional = {"verifier", "claim", "claim_expires", "claim_attempts", "pending", "attempts", "sessions"}
    if (not required <= state.keys() or not state.keys() <= required | optional
            or type(state["version"]) is not int or state["version"] != 1
            or state["mode"] not in ("unclaimed", "recovery", "generated", "environment")
            or not isinstance(state["generation"], str)
            or not re.fullmatch(r"[0-9a-f]{32}", state["generation"])):
        raise ValueError("Invalid owner state")

    def digest(value: object) -> bool:
        return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None

    def timestamp(value: object) -> bool:
        return type(value) in (int, float) and math.isfinite(value) and value >= 0

    active = state["mode"] in ("generated", "environment")
    if active:
        if not digest(state.get("verifier")) or state.keys() - (required | {"verifier", "attempts", "sessions"}):
            raise ValueError("Invalid owner state")
    elif "verifier" in state:
        raise ValueError("Invalid owner state")
    if "claim" in state and (not digest(state["claim"]) or "pending" in state
                             or "claim_attempts" not in state):
        raise ValueError("Invalid owner state")
    if "claim_expires" in state and not timestamp(state["claim_expires"]):
        raise ValueError("Invalid owner state")
    if "claim_attempts" in state and (type(state["claim_attempts"]) is not int
                                      or not 0 <= state["claim_attempts"] <= 5):
        raise ValueError("Invalid owner state")
    if "pending" in state:
        pending = state["pending"]
        if (not isinstance(pending, dict)
                or not {"verifier", "ack"} <= pending.keys()
                or not pending.keys() <= {"verifier", "ack", "expires"}
                or not digest(pending["verifier"]) or not digest(pending["ack"])
                or ("expires" in pending and not timestamp(pending["expires"]))):
            raise ValueError("Invalid owner state")
    if "sessions" in state:
        sessions = state["sessions"]
        if (not isinstance(sessions, dict) or sessions.keys() != {"origin", "entries"}
                or not digest(sessions["origin"]) or not isinstance(sessions["entries"], dict)
                or len(sessions["entries"]) > 100 or (not active and sessions["entries"])):
            raise ValueError("Invalid owner sessions")
        for key, row in sessions["entries"].items():
            if (not digest(key) or not isinstance(row, dict) or row.keys() != {"expires"}
                    or not timestamp(row["expires"])):
                raise ValueError("Invalid owner sessions")
    attempts = state.get("attempts", [])
    if not isinstance(attempts, list) or len(attempts) > 10 or not all(timestamp(at) for at in attempts):
        raise ValueError("Invalid owner state")


class CredentialStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.records: tuple[Credential, ...] = ()
        self.owner: dict = {}
        self.enrollment: dict = {}
        self.lifecycle: dict = {}
        self.integration: dict = {}
        self._lock = threading.RLock()
        self._transaction_active = False
        self.load()

    @staticmethod
    def _validate(records: tuple[Credential, ...]) -> None:
        if (
            len({r.id for r in records}) != len(records)
            or len({r.verifier for r in records}) != len(records)
            or len({r.subject for r in records if r.role == Role.OWNER}) > 1
        ):
            raise ValueError("Ambiguous credential schema")
        subjects: dict[str, Role] = {}
        for record in records:
            if subjects.setdefault(record.subject, record.role) != record.role:
                raise ValueError("Ambiguous principal identity")

    @staticmethod
    def _validate_integrations(state: dict, records: tuple[Credential, ...]) -> None:
        by_id = {r.id: r for r in records}
        for row in state.get("requests", {}).values():
            if row["credential_id"]:
                record = by_id.get(row["credential_id"])
                if record is None or (record.role, record.subject) != (Role.INTEGRATION, row["agent_id"]):
                    raise ValueError("Invalid integration credential binding")

    def load(self) -> None:
        self.owner = {}
        self.enrollment = {}
        self.lifecycle = {}
        self.integration = {}
        self.records = ()  # A failed reload never leaves stale access active.
        if not self.path.exists():
            return
        section = "$"
        try:
            with self.path.open(encoding="utf-8") as stream:
                os.fchmod(stream.fileno(), 0o600)
                data = json.load(stream, object_pairs_hook=unique_object)
            if (
                not isinstance(data, dict)
                or set(data) != ({1: {"version", "credentials"},
                                  2: {"version", "credentials", "owner"},
                                  3: {"version", "credentials", "owner", "enrollment"},
                                  4: {"version", "credentials", "owner", "enrollment", "lifecycle"},
                                  5: {"version", "credentials", "owner", "enrollment", "lifecycle", "integration"}}
                                 .get(data.get("version"), set()))
                or type(data["version"]) is not int
                or data["version"] not in (1, 2, 3, 4, 5)
            ):
                raise ValueError
            section = "credentials"
            records = tuple(Credential(**{**row, "role": Role(row["role"])}) for row in data["credentials"])
            self._validate(records)
            section = "owner"
            validate_owner_state(data.get("owner", {}))
            section = "enrollment"
            validate_enrollment(data.get("enrollment", {}))
            section = "lifecycle"
            validate_lifecycle(data.get("lifecycle", {}))
            section = "integration"
            validate_integration(data.get("integration", {}))
            if data["version"] == 5 and not data["integration"]:
                raise ValueError("Invalid integration state")
            self._validate_integrations(data.get("integration", {}), records)
            if not has_capacity(data.get("lifecycle", {}), [r.verifier for r in records]):
                raise ValueError("Missing revocation headroom")
            if data["version"] == 4 and not data["lifecycle"]:
                raise ValueError("Invalid lifecycle state")
            if data["version"] == 3 and not data["enrollment"]:
                raise ValueError("Invalid enrollment state")
        except (ValueError, TypeError, KeyError, UnicodeError, OSError):
            from vauxr.config_files import invalid

            raise invalid(self.path, section, "Invalid credential store; validate credentials, owner and enrollment/lifecycle/integration schemas") from None
        owner = data.get("owner", {})
        if not isinstance(owner, dict):
            raise ValueError("Invalid credential store")  # noqa: TRY004
        self.owner = owner
        self.enrollment = data.get("enrollment", {})
        self.lifecycle = data.get("lifecycle", {})
        self.integration = data.get("integration", {})
        self.records = records

    @contextmanager
    def transaction(self) -> Iterator["CredentialStore"]:
        """Serialize read/modify/durable-write across console and server processes.

        Downstream writers MUST build snapshots inside this boundary.
        """
        with self._lock:
            if self._transaction_active:
                yield self
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.path.with_suffix(".lock"), os.O_CREAT | os.O_RDWR, 0o600)
            try:
                os.fchmod(fd, 0o600)
                fcntl.flock(fd, fcntl.LOCK_EX)
                self.load()
                self._transaction_active = True
                yield self
            finally:
                self._transaction_active = False
                os.close(fd)

    def save_owner(self, owner: dict) -> None:
        if not self._transaction_active:
            raise RuntimeError("Owner writes require a store transaction")
        validate_owner_state(owner)
        self.owner = owner
        try:
            self.replace(self.records)
        except BaseException:
            self.load()
            raise

    def save_enrollment(self, enrollment: dict, records: tuple[Credential, ...] | None = None) -> None:
        """Commit consumption and issuance together; preserve owner and other clients."""
        if not self._transaction_active:
            raise RuntimeError("Enrollment writes require a store transaction")
        validate_enrollment(enrollment)
        self.enrollment = enrollment
        try:
            self.replace(self.records if records is None else records)
        except BaseException:
            self.load()
            raise

    def replace(self, records: tuple[Credential, ...]) -> None:
        """Internal durable schema boundary, not an owner or enrollment API."""
        self._validate(records)
        old = {r.id: r for r in self.records}
        for record in records:
            previous = old.get(record.id)
            if previous and (previous.role, previous.subject, previous.verifier) != (
                record.role,
                record.subject,
                record.verifier,
            ):
                raise ValueError("Credential IDs are immutable; replacement requires a new ID")
        validate_owner_state(self.owner)
        validate_enrollment(self.enrollment)
        validate_lifecycle(self.lifecycle)
        validate_integration(self.integration)
        self._validate_integrations(self.integration, records)
        if not has_capacity(self.lifecycle, [r.verifier for r in records]):
            from vauxr.provisioning.enrollment import EnrollmentError

            raise EnrollmentError("capacity")
        payload = {"version": 2, "credentials": [asdict(r) for r in records], "owner": self.owner}
        if self.enrollment:
            payload.update(version=3, enrollment=self.enrollment)
        if self.lifecycle:
            payload.update(version=4, enrollment=self.enrollment, lifecycle=self.lifecycle)
        if self.integration:
            payload.update(version=5, enrollment=self.enrollment, lifecycle=self.lifecycle,
                           integration=self.integration)
        try:
            atomic_private_json(self.path, payload)
        except OSError:
            # A directory fsync can fail after rename. Never retain a different
            # authorization snapshot from the file that is now visible.
            self.load()
            from vauxr.agents.registry import retire_invalid

            try:
                retire_invalid(self)
            except OSError:
                import logging

                logging.getLogger("vauxr.config").error(
                    "agents.json: failed to persist retired routing after an authz.json write failure; "
                    "restore writable storage and restart Vauxr; unusable credentials remain rejected"
                )
            raise
        self.records = records
        from vauxr.agents.registry import retire_invalid

        retire_invalid(self)

    def integration_agent_valid(self, row: dict, records: tuple[Credential, ...] | None = None) -> bool:
        """Completed enrollment with current authority, including rotated replacements."""
        return bool(row["credential_id"]) and row["state"] == "completed" and any(
            record.role == Role.INTEGRATION and record.subject == row["agent_id"] and self.usable(record)
            for record in (self.records if records is None else records)
        )

    def authenticate(self, token: object) -> Principal | None:
        if not isinstance(token, str) or not token or len(token) > 512:
            return None
        try:
            digest = verifier(token)
        except UnicodeError:
            return None
        for record in self.records:
            if hmac.compare_digest(digest, record.verifier) and self.usable(record):
                return Principal(record.role, record.subject, record.id, record.generation)
        return None

    def diagnose_token(self, token: object) -> str:
        """Return a non-secret rejection reason when authenticate(token) returned None."""
        if not isinstance(token, str) or not token:
            return "missing token"
        if len(token) > 512:
            return "invalid token"
        try:
            digest = verifier(token)
        except UnicodeError:
            return "invalid token"
        for record in self.records:
            if hmac.compare_digest(digest, record.verifier):
                return "valid" if self.usable(record) else "revoked"
        return "invalid token"

    def current(self, principal: Principal | None) -> bool:
        return principal is not None and any(
            (r.id, r.role, r.subject) == (principal.credential_id, principal.role, principal.subject)
            and r.generation == principal.credential_generation
            and self.usable(r)
            for r in self.records
        )

    def usable(self, record: Credential) -> bool:
        """Tombstones override even exact restored records; pending delivery is deadline bound."""
        import time

        if not record.enabled or record.verifier in self.lifecycle.get("blocked", []):
            return False
        for row in self.integration.get("requests", {}).values():
            if row["credential_id"] == record.id and row["state"] != "completed":
                return False
        for row in self.lifecycle.get("operations", {}).values():
            if (row["state"] == "delivered" and row["overlap_until"] <= time.time()
                    and record.id in row["old_ids"]):
                return False
            if row["credential_id"] == record.id and row["action"] in ("rotate", "recover"):
                if row["state"] in ("expired", "revoked"):
                    return False
                if row["state"] == "delivered" and row["overlap_until"] <= time.time():
                    return False
        return True
