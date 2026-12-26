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


def speech_credential(backend_id: str) -> str | None:
    store = ProviderStore()
    identity = store.read()["speech_auth"].get(backend_id)
    if identity:
        return resolve_profile(identity)["api_key"]
    return resolve_openai_api_key(instance_id=backend_id)


def speech_auth_headers(
    backend: object | None = None,
    *,
    api_key_override: str | None = None,
) -> dict[str, str]:
    if api_key_override:
        return {"Authorization": f"Bearer {api_key_override}"}
    backend_id = getattr(backend, "id", "openai-tts") if backend is not None else "openai-tts"
    store = ProviderStore()
    identity = store.read()["speech_auth"].get(backend_id)
    if identity:
        try:
            resolved = resolve_profile(identity)
        except ValueError:
            raise ValueError("Provider credential is not configured") from None
        key = resolved["api_key"]
        return {"Authorization": f"Bearer {key}"} if key else {}

    custom_host = (
        backend is not None
        and (
            getattr(backend, "host", "api.openai.com") != "api.openai.com"
            or getattr(backend, "port", 443) != 443
        )
    )
    secrets = SecretStore(directory()).read()
    instance_secret = secrets.get(f"plugin:openai:instance:{backend_id}:api_key") or None
    key = (
        instance_secret
        or (os.environ.get("HUSH_API_KEY") if custom_host else None)
        or resolve_openai_api_key()
    )
    if not key:
        raise ValueError("OPENAI_API_KEY is not configured")
    return {"Authorization": f"Bearer {key}"}
