"""OpenAI speech and realtime credential resolution helpers.

Reads Tier 2 instance secrets, Tier 1 plugin secrets, optional HUSH_API_KEY
for custom endpoints, and OPENAI_API_KEY environment fallback without leaking
provider-specific auth logic into core settings modules.
"""

from __future__ import annotations

import os
from pathlib import Path

from vauxr.config import EnvVars
from vauxr.plugins.settings import PluginStore
from vauxr.settings.providers import ProviderStore, SecretStore, directory, resolve_profile


def plugin_openai_secret(instance_id: str | None = None, root: Path | None = None) -> str | None:
    """Read OpenAI API key from PluginHost SecretStore (Tier 2 instance -> Tier 1 plugin)."""
    secrets = SecretStore(root or directory()).read()
    if instance_id:
        inst_key = secrets.get(f"plugin:openai:instance:{instance_id}:api_key")
        if inst_key:
            return inst_key
    return secrets.get("plugin:openai:api_key") or None


def resolve_openai_api_key(instance_id: str | None = None, root: Path | None = None) -> str | None:
    """Resolve OpenAI API key honoring explicit plugin credential source selection.

    Tier 2 instance secrets override Tier 1 when set. For Tier 1, an explicit
    secret_sources["api_key"] setting on the openai plugin selects either
    "environment" (OPENAI_API_KEY) or "saved" (SecretStore). When no explicit
    source is stored, defaults to saved SecretStore credential with
    OPENAI_API_KEY environment fallback.
    """
    base = root or directory()
    secrets = SecretStore(base).read()
    if instance_id:
        inst_key = secrets.get(f"plugin:openai:instance:{instance_id}:api_key")
        if inst_key:
            return inst_key
    try:
        source = PluginStore(base).get_secret_source("openai", "api_key")
    except (OSError, ValueError, TypeError):
        source = None
    if source == "environment":
        return EnvVars.OPENAI_API_KEY.read()
    if source == "saved":
        return secrets.get("plugin:openai:api_key") or None
    return secrets.get("plugin:openai:api_key") or EnvVars.OPENAI_API_KEY.read()


def _speech_profile_id(store: ProviderStore, backend_id: str) -> str | None:
    data = store.read()
    identity = data["speech_auth"].get(backend_id)
    if identity:
        return str(identity)
    if ":" in backend_id:
        prefix = backend_id.split(":", 1)[0]
        if any(p["id"] == prefix for p in data.get("profiles", [])):
            return prefix
    return None


def speech_credential(backend_id: str) -> str | None:
    store = ProviderStore()
    identity = _speech_profile_id(store, backend_id)
    if identity:
        return resolve_profile(identity)["api_key"]
    return resolve_openai_api_key(instance_id=backend_id)


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def is_custom_openai_host(backend: object | None) -> bool:
    """Return True when a backend targets a host or port other than api.openai.com:443."""
    return backend is not None and (
        getattr(backend, "host", "api.openai.com") != "api.openai.com"
        or getattr(backend, "port", 443) != 443
    )


def _profile_uses_restricted_env_auth(store: ProviderStore, profile_id: str) -> bool:
    profile = next((p for p in store.read()["profiles"] if p["id"] == profile_id), None)
    if profile is None or profile.get("auth") != "environment":
        return False
    from vauxr.settings.providers import provider_specs

    spec = provider_specs(include_disabled=True).get(profile["provider"])
    return bool(spec is not None and spec.restrict_env_auth_to_default_endpoint)


def speech_auth_headers(
    backend: object | None = None,
    *,
    api_key_override: str | None = None,
) -> dict[str, str]:
    if api_key_override:
        return {"Authorization": f"Bearer {api_key_override}"}
    backend_id = getattr(backend, "id", "openai-tts") if backend is not None else "openai-tts"
    custom_host = is_custom_openai_host(backend)
    store = ProviderStore()
    identity = _speech_profile_id(store, backend_id)
    if identity:
        if custom_host and _profile_uses_restricted_env_auth(store, identity):
            raise ValueError("Environment authentication cannot be used with a custom host")
        try:
            resolved = resolve_profile(identity)
        except ValueError:
            raise ValueError("Provider credential is not configured") from None
        key = resolved["api_key"]
        return {"Authorization": f"Bearer {key}"} if key else {}

    secrets = SecretStore(directory()).read()
    instance_secret = secrets.get(f"plugin:openai:instance:{backend_id}:api_key") or None
    if custom_host:
        if instance_secret:
            return {"Authorization": f"Bearer {instance_secret}"}
        backend_kind = getattr(backend, "kind", None)
        backend_host = getattr(backend, "host", "")
        if backend_kind != "realtime":
            hush_key = os.environ.get("HUSH_API_KEY") or None
            if hush_key:
                return {"Authorization": f"Bearer {hush_key}"}
            if backend_host in _LOOPBACK_HOSTS:
                key = resolve_openai_api_key()
                if key:
                    return {"Authorization": f"Bearer {key}"}
        raise ValueError("Provider credential is not configured for custom host")

    key = instance_secret or resolve_openai_api_key()
    if not key:
        raise ValueError("OPENAI_API_KEY is not configured")
    return {"Authorization": f"Bearer {key}"}
