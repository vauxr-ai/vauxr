"""Validated connection profiles; secrets never form part of a public view.

Runtime consumers call resolve_profile(id). Speech deployments retain their own
model/voice selections; sharing a profile shares authentication only. Built-in
declarative ProviderSpec presets are merged with plugin-contributed specs and
explicit registrations for validation, model discovery, and UI rendering.
"""

from __future__ import annotations

import os
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from vauxr.config import get_config
from vauxr.config_files import locked, read_json, update_json, write_json
from vauxr.locality import classify_endpoint_locality

ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}\Z")

ProviderProtocol = Literal["openai", "anthropic", "google", "ollama"]
_AUTH_ORDER: tuple[str, ...] = ("environment", "inline", "none")


@dataclass(frozen=True)
class ProviderSpec:
    """Declarative validation and capability contract for one provider type."""

    id: str
    label: str = ""
    protocol: ProviderProtocol = "openai"
    allowed_auth: frozenset[str] = frozenset({"none", "inline", "environment"})
    env_var: str | None = None
    default_endpoint: str | None = None
    require_auth_on_default_endpoint: bool = False
    restrict_env_auth_to_default_endpoint: bool = False
    speech_profile_adapters: frozenset[str] = frozenset()


BUILTIN_PROVIDER_SPECS: tuple[ProviderSpec, ...] = (
    ProviderSpec(
        id="openai",
        label="OpenAI",
        protocol="openai",
        default_endpoint="https://api.openai.com",
        env_var="OPENAI_API_KEY",
        allowed_auth=frozenset({"none", "environment", "inline"}),
        require_auth_on_default_endpoint=True,
        restrict_env_auth_to_default_endpoint=True,
    ),
    ProviderSpec(
        id="openrouter",
        label="OpenRouter",
        protocol="openai",
        default_endpoint="https://openrouter.ai/api/v1",
        env_var="OPENROUTER_API_KEY",
        allowed_auth=frozenset({"environment", "inline"}),
    ),
    ProviderSpec(
        id="anthropic",
        label="Anthropic",
        protocol="anthropic",
        default_endpoint="https://api.anthropic.com",
        env_var="ANTHROPIC_API_KEY",
        allowed_auth=frozenset({"environment", "inline"}),
    ),
    ProviderSpec(
        id="google",
        label="Google Gemini",
        protocol="google",
        default_endpoint="https://generativelanguage.googleapis.com",
        env_var="GOOGLE_API_KEY",
        allowed_auth=frozenset({"environment", "inline"}),
    ),
    ProviderSpec(
        id="ollama",
        label="Ollama",
        protocol="ollama",
        default_endpoint="http://localhost:11434",
        allowed_auth=frozenset({"none", "inline"}),
    ),
    ProviderSpec(
        id="openai-compatible",
        label="Custom OpenAI-Compatible",
        protocol="openai",
        default_endpoint="",
        allowed_auth=frozenset({"none", "inline"}),
    ),
)

_BUILTIN_ORDER: dict[str, int] = {spec.id: idx for idx, spec in enumerate(BUILTIN_PROVIDER_SPECS)}

_registered_specs: dict[str, ProviderSpec] = {}


def register_provider_spec(spec: ProviderSpec) -> None:
    """Register a ProviderSpec for profile validation and capability discovery."""
    _registered_specs[spec.id] = spec


def _merge_provider_spec(base: ProviderSpec | None, incoming: ProviderSpec) -> ProviderSpec:
    if base is None:
        return incoming
    return ProviderSpec(
        id=base.id,
        label=incoming.label or base.label,
        protocol=incoming.protocol or base.protocol,
        allowed_auth=incoming.allowed_auth,
        env_var=incoming.env_var if incoming.env_var is not None else base.env_var,
        default_endpoint=(
            incoming.default_endpoint if incoming.default_endpoint is not None else base.default_endpoint
        ),
        require_auth_on_default_endpoint=(
            base.require_auth_on_default_endpoint or incoming.require_auth_on_default_endpoint
        ),
        restrict_env_auth_to_default_endpoint=(
            base.restrict_env_auth_to_default_endpoint or incoming.restrict_env_auth_to_default_endpoint
        ),
        speech_profile_adapters=base.speech_profile_adapters | incoming.speech_profile_adapters,
    )


def _extract_provider_spec(obj: object) -> ProviderSpec | None:
    if obj is None:
        return None
    spec = getattr(obj, "PROVIDER_SPEC", None)
    if isinstance(spec, ProviderSpec):
        return spec
    provider_fn = getattr(obj, "provider_spec", None)
    if callable(provider_fn):
        candidate = provider_fn()
        if isinstance(candidate, ProviderSpec):
            return candidate
    return None


def provider_specs(*, include_disabled: bool = True) -> dict[str, ProviderSpec]:
    """Collect active ProviderSpec entries from built-ins, plugins, and registrations."""
    specs: dict[str, ProviderSpec] = {spec.id: spec for spec in BUILTIN_PROVIDER_SPECS}

    try:
        from vauxr.plugins.host import get_default_host

        host = get_default_host()
        for record in host.plugins.values():
            if not include_disabled and record.state != "enabled":
                continue
            spec = _extract_provider_spec(record.adapter)
            if spec is None and record.descriptor is not None:
                spec = _extract_provider_spec(record.descriptor.factory)
            if spec is not None:
                specs[spec.id] = _merge_provider_spec(specs.get(spec.id), spec)
    except Exception:  # noqa: BLE001
        pass

    if include_disabled:
        try:
            from vauxr.plugins.host import iter_bundled_entry_points

            for ep in iter_bundled_entry_points():
                loaded = ep.load()
                descriptor = loaded() if callable(loaded) else loaded
                spec = _extract_provider_spec(getattr(descriptor, "factory", None))
                if spec is not None:
                    specs[spec.id] = _merge_provider_spec(specs.get(spec.id), spec)
        except Exception:  # noqa: BLE001
            pass

    for spec_id, spec in _registered_specs.items():
        specs[spec_id] = _merge_provider_spec(specs.get(spec_id), spec)
    return specs


def provider_matches_compatible(
    provider_id: str,
    allowed: Collection[str],
    *,
    specs: Mapping[str, ProviderSpec] | None = None,
) -> bool:
    """Return True if provider_id or its declared protocol is in allowed."""
    if not allowed or not provider_id:
        return False
    if provider_id in allowed:
        return True
    resolved_specs = specs if specs is not None else provider_specs(include_disabled=True)
    spec = resolved_specs.get(provider_id)
    return spec is not None and spec.protocol in allowed


def _env_credential(spec: ProviderSpec | None) -> str | None:
    if spec is None or not spec.env_var:
        return None
    return os.environ.get(spec.env_var) or None


def directory() -> Path:
    return Path(get_config().data_dir)


def text(value: object, maximum: int = 200) -> bool:
    return isinstance(value, str) and 0 < len(value) <= maximum and not any(ord(c) < 32 for c in value)


def validate_profile(profile: object) -> dict:
    if not isinstance(profile, dict) or set(profile) != {
        "id",
        "name",
        "provider",
        "endpoint",
        "model",
        "auth",
    }:
        raise ValueError("Profile requires id, name, provider, endpoint, model and auth")
    if not isinstance(profile["id"], str) or not ID.fullmatch(profile["id"]):
        raise ValueError("Invalid profile ID")
    if not all(text(profile[k]) for k in ("name", "model")):
        raise ValueError("Name and model must be nonempty bounded strings")
    specs = provider_specs(include_disabled=True)
    spec = specs.get(profile["provider"]) if isinstance(profile["provider"], str) else None
    if spec is None or profile["auth"] not in ("none", "environment", "inline"):
        raise ValueError("Unsupported provider or authentication method")
    endpoint = profile["endpoint"]
    try:
        url = urlsplit(endpoint) if text(endpoint, 500) else None
        if (
            url is None
            or url.scheme not in ("http", "https")
            or not url.hostname
            or url.username
            or url.password
            or url.query
            or url.fragment
            or url.port == 0
        ):
            raise ValueError
        if profile["auth"] not in spec.allowed_auth:
            raise ValueError
        if (
            spec.default_endpoint
            and spec.require_auth_on_default_endpoint
            and endpoint == spec.default_endpoint
            and profile["auth"] == "none"
        ):
            raise ValueError
        if (
            spec.default_endpoint
            and spec.restrict_env_auth_to_default_endpoint
            and endpoint != spec.default_endpoint
            and profile["auth"] == "environment"
        ):
            raise ValueError
    except (ValueError, TypeError):
        raise ValueError(
            "Use an HTTP(S) endpoint without embedded credentials"
        ) from None
    return dict(profile)


class SecretStore:
    """Separate atomic JSON store. mkstemp + replacement keeps writes mode 0600."""

    def __init__(self, root: Path) -> None:
        self.path = root / "settings-secrets.json"

    def read(self) -> dict[str, str]:
        if not self.path.exists():
            return {}
        data = read_json(self.path)
        if (
            not isinstance(data, dict)
            or set(data) != {"version", "values"}
            or type(data["version"]) is not int
            or data["version"] != 1
            or not isinstance(data["values"], dict)
            or not all(isinstance(k, str) and text(v, 8192) for k, v in data["values"].items())
        ):
            raise ValueError("Invalid secret store schema")
        os.chmod(self.path, 0o600)
        return data["values"]

    def change(self, replacements: dict[str, str], clear: list[str]) -> None:
        if not all(text(v, 8192) for v in replacements.values()) or set(replacements) & set(clear):
            raise ValueError("Supply a nonempty replacement or clear, never both")
        with locked(self.path):
            values = self.read()
            values.update(replacements)
            for key in clear:
                values.pop(key, None)
            write_json(self.path, {"version": 1, "values": values})


class ProviderStore:
    def __init__(self, root: Path | None = None) -> None:
        self.root = root if root is not None else directory()
        self.path = self.root / "provider-settings.json"
        self.secrets = SecretStore(self.root)

    def read(self) -> dict:
        data = (
            read_json(self.path) if self.path.exists() else {"version": 1, "profiles": [], "speech_auth": {}}
        )
        self.validate(data)
        return data

    @staticmethod
    def validate(data: object) -> None:
        if (
            not isinstance(data, dict)
            or set(data) != {"version", "profiles", "speech_auth"}
            or type(data["version"]) is not int
            or data["version"] != 1
            or not isinstance(data["profiles"], list)
            or len(data["profiles"]) > 32
            or not isinstance(data["speech_auth"], dict)
        ):
            raise ValueError("Invalid provider settings schema")
        profiles = {p["id"]: p for p in (validate_profile(p) for p in data["profiles"])}
        if len(profiles) != len(data["profiles"]):
            raise ValueError("Duplicate profile IDs")
        specs = provider_specs(include_disabled=True)
        speech_capable_providers = {
            spec_id for spec_id, spec in specs.items() if spec.speech_profile_adapters
        }
        for backend, profile in data["speech_auth"].items():
            if (
                not isinstance(backend, str)
                or not isinstance(profile, str)
                or profiles.get(profile, {}).get("provider") not in speech_capable_providers
            ):
                raise ValueError("Speech authentication requires a speech-capable provider profile")

    def view(self) -> dict:
        data = self.read()
        secrets = self.secrets.read()
        active_specs = provider_specs(include_disabled=False)
        all_specs = provider_specs(include_disabled=True)
        env_configured = {
            spec_id: bool(_env_credential(spec))
            for spec_id, spec in active_specs.items()
            if spec.env_var
        }
        ordered_specs = sorted(
            active_specs.values(),
            key=lambda s: (_BUILTIN_ORDER.get(s.id, len(_BUILTIN_ORDER)), s.id),
        )
        return {
            **data,
            "provider_specs": [
                {
                    "id": spec.id,
                    "label": spec.label or spec.id,
                    "protocol": spec.protocol,
                    "default_endpoint": spec.default_endpoint or "",
                    "allowed_auth": [m for m in _AUTH_ORDER if m in spec.allowed_auth],
                    "env_var": spec.env_var,
                    "env_configured": bool(_env_credential(spec)),
                    "require_auth_on_default_endpoint": spec.require_auth_on_default_endpoint,
                    "restrict_env_auth_to_default_endpoint": spec.restrict_env_auth_to_default_endpoint,
                    "speech_capable": bool(spec.speech_profile_adapters),
                }
                for spec in ordered_specs
            ],
            "profiles": [
                {
                    **p,
                    "locality": classify_endpoint_locality(p["endpoint"]),
                    "credential_configured": bool(
                        _env_credential(all_specs.get(p["provider"]))
                        if p["auth"] == "environment"
                        else secrets.get("provider:" + p["id"])
                        if p["auth"] == "inline"
                        else False
                    ),
                }
                for p in data["profiles"]
            ],
            "capabilities": {
                "providers": sorted(active_specs),
                "speech_profile_adapters": sorted(
                    {adapter for spec in active_specs.values() for adapter in spec.speech_profile_adapters}
                ),
                "realtime_auth": "profile_or_environment",
                "discovery": "models only; metadata, no inference",
                "environment_configured": env_configured,
                **{
                    f"{spec_id}_environment_configured": configured
                    for spec_id, configured in env_configured.items()
                },
            },
        }

    def save(self, identity: str, body: object) -> dict:
        if not isinstance(body, dict) or body.keys() - {
            "name",
            "provider",
            "endpoint",
            "model",
            "auth",
            "credential",
            "clear_credential",
        }:
            raise ValueError("Unknown profile fields")
        profile = validate_profile(
            {"id": identity, **{k: v for k, v in body.items() if k not in {"credential", "clear_credential"}}}
        )
        clear = body.get("clear_credential", False)
        credential = body.get("credential")
        if type(clear) is not bool or ("credential" in body and (not text(credential, 8192) or clear)):
            raise ValueError("Supply a nonempty credential or explicit clear")
        if credential is not None and profile["auth"] != "inline":
            raise ValueError("Credential replacement requires inline authentication")
        # Serialize config and secrets under the config lock. Both files are atomic;
        # an interrupted multi-file change can leave an unused secret, never a leak.
        with locked(self.path):
            data = self.read()
            previous = next((p for p in data["profiles"] if p["id"] == identity), None)
            if previous and previous["provider"] != profile["provider"]:
                raise ValueError("Create a new profile to change provider type")
            if (
                previous
                and previous["endpoint"] != profile["endpoint"]
                and profile["auth"] == "inline"
                and credential is None
                and not clear
                and self.secrets.read().get("provider:" + identity)
            ):
                raise ValueError("Re-enter or clear the saved credential when changing a profile endpoint")
            data["profiles"] = [p for p in data["profiles"] if p["id"] != identity] + [profile]
            self.validate(data)
            self.secrets.change(
                {"provider:" + identity: credential} if credential is not None else {},
                ["provider:" + identity] if clear else [],
            )
            write_json(self.path, data)
        return self.view()

    def bind_speech(self, backend_id: str, profile_id: str | None) -> dict:
        from vauxr.speech.store import get_store

        backend = get_store().backends.get(backend_id)
        active_specs = provider_specs(include_disabled=False)
        speech_adapters = {
            adapter for spec in active_specs.values() for adapter in spec.speech_profile_adapters
        }
        if backend is None or backend.adapter not in speech_adapters:
            raise ValueError("Shared authentication is not supported for this speech backend")
        if profile_id is not None and not isinstance(profile_id, str):
            raise ValueError("Choose a profile or null for environment authentication")

        def change(existing: dict) -> dict:
            source = existing or self.read()
            data = {**source, "speech_auth": dict(source["speech_auth"])}
            if profile_id is None:
                data["speech_auth"].pop(backend_id, None)
            else:
                profile = next((p for p in data["profiles"] if p["id"] == profile_id), None)
                spec = (
                    provider_specs(include_disabled=True).get(profile["provider"])
                    if profile is not None
                    else None
                )
                if (
                    profile is not None
                    and profile.get("auth") == "environment"
                    and spec is not None
                    and spec.restrict_env_auth_to_default_endpoint
                    and spec.default_endpoint
                ):
                    parsed_default = urlsplit(spec.default_endpoint)
                    default_host = parsed_default.hostname
                    default_port = parsed_default.port or (
                        443 if parsed_default.scheme == "https" else 80
                    )
                    if backend.host != default_host or backend.port != default_port:
                        raise ValueError(
                            "Environment authentication cannot be bound to a custom speech host"
                        )
                data["speech_auth"][backend_id] = profile_id
            self.validate(data)
            return data

        update_json(self.path, change)
        return self.view()


def resolve_profile(profile_id: str, directory: Path | None = None) -> dict:
    """Internal adapter seam. Never serialize this result into an HTTP response."""
    store = ProviderStore(directory)
    profile = next((p for p in store.read()["profiles"] if p["id"] == profile_id), None)
    if profile is None:
        raise ValueError("Provider profile unavailable")
    spec = provider_specs(include_disabled=True).get(profile["provider"])
    key = (
        _env_credential(spec)
        if profile["auth"] == "environment"
        else store.secrets.read().get("provider:" + profile_id)
        if profile["auth"] == "inline"
        else None
    )
    if profile["auth"] != "none" and not key:
        raise ValueError("Provider credential is not configured")
    return {
        "provider": profile["provider"],
        "endpoint": profile["endpoint"],
        "model": profile["model"],
        "api_key": key,
    }
