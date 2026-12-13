"""Owner contract v1. Random credentials only; console authority is local OS access."""

import hmac
import ipaddress
import logging
import re
import secrets
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from vauxr.auth.policy import Principal, Role
from vauxr.auth.store import CredentialStore, verifier

log = logging.getLogger("vauxr.owner")

TOKEN_PATTERN = re.compile(r"vx_op_[A-Za-z0-9_-]{43}\Z")
# Persistent owner sessions use the recommended 30-day lifetime. Individual
# sessions remain revocable by logout, owner-key/recovery changes, or origin
# changes.
SESSION_SECONDS = 30 * 24 * 60 * 60


def generate_token() -> str:
    return "vx_op_" + secrets.token_urlsafe(32)


def environment_token() -> str | None:
    from vauxr.config import EnvVars

    token = EnvVars.OPERATOR_TOKEN.read()
    if token is not None and not TOKEN_PATTERN.fullmatch(token):
        raise ValueError("OPERATOR_TOKEN must be generated with vauxr owner generate-token; empty is invalid")
    return token


def trusted_origin(value: str, scheme: str = "https") -> str:
    """Require canonical ASCII DNS/IP authority; never derive trust from a request."""
    error = "Owner origin must be an exact canonical " + scheme.upper() + " origin"
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ValueError(error) from None
    if (parsed.scheme != scheme or not parsed.hostname or parsed.username or parsed.password
            or parsed.path or parsed.query or parsed.fragment or value != f"{scheme}://{parsed.netloc}"):
        raise ValueError(error)
    host = parsed.hostname
    if "%" in host:
        raise ValueError(error)
    try:
        address = ipaddress.ip_address(host)
        canonical_host = f"[{address}]" if address.version == 6 else str(address)
    except ValueError:
        # Browsers interpret a numeric final label as IPv4, including shortened,
        # integer, octal and hexadecimal forms. Only ipaddress's canonical dotted
        # decimal above is allowed; these must never fall through as DNS names.
        if re.fullmatch(r"(?:[0-9]+|0x[0-9a-f]*)", host.rsplit(".", 1)[-1]):
            raise ValueError(error) from None
        if len(host) > 253 or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                                      for label in host.split(".")):
            raise ValueError(error) from None
        canonical_host = host
    authority = canonical_host + (f":{port}" if port is not None else "")
    # Browsers omit explicit default ports from both Host and Origin.
    if parsed.netloc != authority or port in (0, {"http": 80, "https": 443}[scheme]):
        raise ValueError(error)
    return value


def configured_origin() -> str:
    from vauxr.config import get_config

    return get_config().owner.origin


class OwnerError(Exception):
    """Only fixed public error codes may cross this boundary."""


@dataclass
class Session:
    generation: str
    expires: float
    csrf: str = field(repr=False)


class OwnerAuth:
    def __init__(self, store: CredentialStore, override: str | None = None, *, origin: str = "") -> None:
        if override is not None and not TOKEN_PATTERN.fullmatch(override):
            raise ValueError("Invalid OPERATOR_TOKEN; use vauxr owner generate-token")
        self.store = store
        self.override = verifier(override) if override is not None else None
        self._origin = origin

    def bind_origin(self, origin: str) -> None:
        """Transport changes discard all sessions, including an A -> B -> A transition."""
        with self.store.transaction():
            state = self._state()
            if state.get("sessions", {}).get("origin") != verifier(origin):
                self.store.save_owner({**state, "sessions": {"origin": verifier(origin), "entries": {}}})
            self._origin = origin

    def _save_authority(self, state: dict) -> None:
        """Changing owner authority revokes sessions but retains the origin binding."""
        sessions = self.store.owner.get("sessions")
        if sessions is not None:
            state = {**state, "sessions": {"origin": sessions["origin"], "entries": {}}}
        self.store.save_owner(state)

    def _sessions(self, state: dict) -> dict:
        sessions = state.get("sessions", {})
        if sessions.get("origin") != verifier(self._origin):
            log.warning("owner auth rejected: origin binding mismatch")
            raise OwnerError("invalid_login")
        return sessions["entries"]

    @staticmethod
    def _csrf(cookie: str) -> str:
        # Domain separation: neither the stored cookie verifier nor this CSRF
        # value can be used as a cookie or to reconstruct one.
        return hmac.digest(cookie.encode("utf-8"), b"vauxr:owner-csrf:v1", "sha256").hex()

    def _state(self) -> dict:
        state = self.store.owner
        if state and (state.get("version") != 1 or state.get("mode") not in
                      {"unclaimed", "generated", "environment", "recovery"}
                      or not isinstance(state.get("generation"), str)):
            raise ValueError("Invalid owner state")
        return state

    def initialize(self) -> None:
        with self.store.transaction():
            state = self._state()
            if self.override is not None:
                if state.get("mode") != "environment" or state.get("verifier") != self.override:
                    self._save_authority({"version": 1, "mode": "environment",
                                           "generation": secrets.token_hex(16), "verifier": self.override})
            elif state.get("mode") == "environment":
                self._save_authority({"version": 1, "mode": "recovery",
                                       "generation": secrets.token_hex(16)})
            elif not state:
                self._save_authority({"version": 1, "mode": "unclaimed",
                                       "generation": secrets.token_hex(16)})

            if self._origin or "sessions" not in self.store.owner:
                self.bind_origin(self._origin)

    def status(self) -> dict:
        with self.store.transaction():
            state = self._state()
            return {"version": 1, "state": state.get("mode", "unclaimed"),
                    "environment_managed": state.get("mode") == "environment"}

    def console_claim(self, recover: bool = False) -> str:
        with self.store.transaction():
            state = self._state()
            if self.override is not None or state.get("mode") == "environment":
                raise OwnerError("Replace the authoritative OPERATOR_TOKEN environment value and restart; "
                                 "or remove it and restart, then run recover. "
                                 "Persisted rotation cannot override it.")
            if not recover and state.get("mode", "unclaimed") != "unclaimed":
                raise OwnerError("Already claimed; use the explicit recover command")
            code = secrets.token_urlsafe(24)
            self._save_authority({"version": 1, "mode": "recovery" if recover else "unclaimed",
                                   "generation": secrets.token_hex(16), "claim": verifier(code),
                                   "claim_attempts": 0})
            log.info("owner %s code generated in %s", "recovery" if recover else "claim", self.store.path.parent)
            return code

    def rate_limit(self, *, action: str = "auth") -> None:
        with self.store.transaction():
            state = dict(self._state())
            now = time.time()
            attempts = [at for at in state.get("attempts", []) if now - at < 60]
            if len(attempts) >= 10:
                log.warning("owner %s rejected: rate limited", action)
                raise OwnerError("rate_limited")
            state["attempts"] = [*attempts, now]
            self.store.save_owner(state)

    @staticmethod
    def _matches(secret: object, digest: object) -> bool:
        if not isinstance(secret, str) or not 0 < len(secret) <= 512 or not isinstance(digest, str):
            return False
        try:
            return hmac.compare_digest(verifier(secret), digest)
        except UnicodeError:
            return False

    def claim(self, code: object) -> dict:
        with self.store.transaction():
            state = dict(self._state())
            mode = state.get("mode", "unclaimed")
            if mode not in {"unclaimed", "recovery"}:
                log.warning("owner claim rejected: already claimed (mode=%s)", mode)
                raise OwnerError("invalid_claim")
            if "claim" not in state:
                log.warning(
                    "owner claim rejected: no active claim in %s (run 'vauxr owner claim' to generate a claim code)",
                    self.store.path.parent,
                )
                raise OwnerError("invalid_claim")
            if state.get("claim_attempts", 0) >= 5:
                state["claim_attempts"] = 5
                self.store.save_owner(state)
                log.warning("owner claim rejected: claim attempts exhausted (5/5); generate a new claim code")
                raise OwnerError("invalid_claim")
            if not self._matches(code, state.get("claim")):
                attempts = min(5, state.get("claim_attempts", 0) + 1)
                state["claim_attempts"] = attempts
                self.store.save_owner(state)
                log.warning("owner claim rejected: invalid claim code (attempt %d/5)", attempts)
                raise OwnerError("invalid_claim")
            token, acknowledgement = generate_token(), secrets.token_urlsafe(32)
            state.pop("claim")
            state.pop("claim_expires", None)
            state["pending"] = {"verifier": verifier(token), "ack": verifier(acknowledgement)}
            self.store.save_owner(state)
            log.debug("owner %s code verified; awaiting token save acknowledgement",
                      "recovery" if mode == "recovery" else "claim")
            return {"version": 1, "operator_token": token, "save_acknowledgement": acknowledgement,
                    "save_required": True}

    def acknowledge(self, acknowledgement: object, saved: object) -> None:
        with self.store.transaction():
            state = self._state()
            pending = state.get("pending")
            if not isinstance(pending, dict) or not pending:
                log.warning("owner save rejected: no pending save acknowledgement")
                raise OwnerError("invalid_acknowledgement")
            if saved is not True or not self._matches(acknowledgement, pending.get("ack")):
                log.warning("owner save rejected: invalid acknowledgement")
                raise OwnerError("invalid_acknowledgement")
            action = "recovered" if state.get("mode") == "recovery" else "claimed"
            self._save_authority({"version": 1, "mode": "generated", "generation": state["generation"],
                                   "verifier": pending["verifier"]})
            log.info("owner %s", action)

    def login(self, token: object) -> tuple[str, Session]:
        with self.store.transaction():
            state = self._state()
            mode = state.get("mode", "unclaimed")
            if mode not in {"generated", "environment"}:
                log.warning("owner login rejected: server is %s (not claimed)", mode)
                raise OwnerError("invalid_login")
            if not self._matches(token, state.get("verifier")):
                log.warning("owner login rejected: invalid operator token")
                raise OwnerError("invalid_login")
            now = time.time()
            entries = {key: value for key, value in self._sessions(state).items()
                       if value["expires"] > now}
            if len(entries) >= 100:
                log.warning("owner login rejected: rate limited (active session limit reached)")
                raise OwnerError("rate_limited")
            cookie = secrets.token_urlsafe(32)
            session = Session(state["generation"], now + SESSION_SECONDS, self._csrf(cookie))
            entries[verifier(cookie)] = {"expires": session.expires}
            self.store.save_owner({**state, "sessions": {**state["sessions"], "entries": entries}})
            log.info("owner login succeeded (active_sessions=%d)", len(entries))
            return cookie, session

    def session(self, cookie: str) -> tuple[Principal, Session] | None:
        if not cookie or len(cookie) > 512:
            return None
        with self.store.transaction():
            state = self._state()
            if (state.get("mode") not in {"generated", "environment"}
                    or state.get("sessions", {}).get("origin") != verifier(self._origin)):
                return None
            row = self._sessions(state).get(verifier(cookie))
            if row is None or row["expires"] <= time.time():
                return None
            session = Session(state["generation"], row["expires"], self._csrf(cookie))
            return Principal(Role.OWNER, "owner", session.generation), session

    def logout(self, cookie: str) -> None:
        with self.store.transaction():
            state = self._state()
            entries = dict(self._sessions(state))
            if entries.pop(verifier(cookie), None) is not None:
                self.store.save_owner({**state, "sessions": {**state["sessions"], "entries": entries}})
                log.info("owner logout succeeded (active_sessions=%d)", len(entries))
