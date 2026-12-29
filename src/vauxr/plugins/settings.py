"""Plugin-declared settings contract, independent of package distribution.

Loaded plugins declare Tier 1 and Tier 2 fields on their PluginManifest.
PluginHost persists non-secret values in data/plugin-settings.json and isolates
secrets in mode-0600 SecretStore; HTTP and public views mask secrets.
"""

from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from vauxr.config_files import locked, read_json, write_json
from vauxr.settings.providers import ID, SecretStore, directory, text

SETTING_FIELD_TYPES = frozenset(
    {"string", "integer", "boolean", "secret", "model_profile", "agent_target"}
)
SECRET_SOURCES = frozenset({"environment", "saved"})
ENV_VAR_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,127}$")


@dataclass(frozen=True)
class SettingField:
    key: str
    label: str
    type: str
    required: bool = False
    default: str | int | bool | None = None
    choices: tuple[str, ...] = ()
    min: int | None = None
    max: int | None = None
    env_var: str | None = None
    multiline: bool = False


def validate_value(field: SettingField, value: object) -> None:
    if field.type == "boolean":
        valid = type(value) is bool
    elif field.type == "integer":
        valid = type(value) is int
    elif field.type == "model_profile":
        valid = isinstance(value, str) and (value == "" or bool(ID.fullmatch(value)))
    elif field.type == "agent_target":
        valid = isinstance(value, str) and len(value) <= 200 and not any(ord(c) < 32 for c in value)
    elif field.type == "string" and field.multiline:
        valid = (
            isinstance(value, str)
            and len(value) <= 4096
            and not any(ord(c) < 32 and c not in ("\n", "\r", "\t") for c in value)
        )
    else:
        valid = isinstance(value, str) and len(value) <= 4096 and not any(ord(c) < 32 for c in value)
    if not valid or (field.required and value == ""):
        raise ValueError("Invalid declared setting type or required value")
    if field.choices and value not in field.choices:
        raise ValueError("Choose a declared setting option")
    if field.type == "integer" and (
        (field.min is not None and value < field.min) or (field.max is not None and value > field.max)
    ):
        raise ValueError("Setting outside declared bounds")


def validate_setting_fields(
    fields: tuple[SettingField, ...],
    *,
    min_fields: int = 0,
    max_fields: int = 32,
) -> None:
    """Validate a tuple of SettingField declarations fail-closed."""
    if not isinstance(fields, tuple) or not min_fields <= len(fields) <= max_fields:
        raise ValueError("Invalid plugin settings field tuple")
    seen: set[str] = set()
    for field in fields:
        if (
            not isinstance(field, SettingField)
            or not isinstance(field.key, str)
            or not ID.fullmatch(field.key)
            or field.key in seen
            or not text(field.label)
            or field.type not in SETTING_FIELD_TYPES
            or type(field.required) is not bool
            or type(field.multiline) is not bool
            or (field.multiline and (field.type != "string" or bool(field.choices)))
            or not isinstance(field.choices, tuple)
            or len(field.choices) > 64
            or len(set(field.choices)) != len(field.choices)
            or any(not text(choice) for choice in field.choices)
            or (field.choices and field.type != "string")
            or (field.type == "secret" and field.default is not None)
            or any(type(bound) is not int for bound in (field.min, field.max) if bound is not None)
            or (field.type != "integer" and (field.min is not None or field.max is not None))
            or (field.min is not None and field.max is not None and field.min > field.max)
            or (
                field.env_var is not None
                and (
                    field.type != "secret"
                    or not isinstance(field.env_var, str)
                    or not ENV_VAR_NAME.fullmatch(field.env_var)
                )
            )
        ):
            raise ValueError("Invalid plugin field declaration")
        if field.default is not None:
            validate_value(field, field.default)
        seen.add(field.key)



def _secret_key(plugin_id: str, key: str, instance_id: str | None = None) -> str:
    if instance_id is None:
        return f"plugin:{plugin_id}:{key}"
    return f"plugin:{plugin_id}:instance:{instance_id}:{key}"


def _env_var_value(env_var: str | None) -> str | None:
    if not env_var:
        return None
    raw = os.environ.get(env_var, "").strip()
    return raw or None


def credential_status_for_field(
    field: SettingField,
    *,
    saved_configured: bool,
    stored_source: str | None = None,
) -> dict[str, object]:
    """Compute non-secret credential source and effective status for a secret field."""
    env_var = field.env_var
    env_configured = bool(_env_var_value(env_var))
    if stored_source in SECRET_SOURCES and (stored_source != "environment" or env_var):
        source = stored_source
    elif saved_configured:
        source = "saved"
    elif env_configured:
        source = "environment"
    else:
        source = "saved"

    if source == "environment":
        effective = "environment" if env_configured else "none"
    else:
        effective = "saved" if saved_configured else "none"

    return {
        "env_var": env_var,
        "env_configured": env_configured,
        "saved_configured": saved_configured,
        "source": source,
        "effective": effective,
    }


def _parse_update_body(
    fields: dict[str, SettingField],
    body: object,
) -> tuple[dict[str, str | int | bool], dict[str, str], list[str], dict[str, str]]:
    if not isinstance(body, dict) or body.keys() - {
        "values",
        "secrets",
        "clear_secrets",
        "secret_sources",
    }:
        raise ValueError("Unknown plugin settings fields")
    values, secrets, clear, secret_sources = (
        body.get("values", {}),
        body.get("secrets", {}),
        body.get("clear_secrets", []),
        body.get("secret_sources", {}),
    )
    if (
        not isinstance(values, dict)
        or not isinstance(secrets, dict)
        or not isinstance(clear, list)
        or not isinstance(secret_sources, dict)
        or any(not isinstance(k, str) for k in clear)
        or len(set(clear)) != len(clear)
        or set(secrets) & set(clear)
        or set(values) & set(secrets)
    ):
        raise ValueError("Invalid plugin settings update")
    for key, value in {**values, **secrets}.items():
        if key not in fields or (fields[key].type == "secret") != (key in secrets):
            raise ValueError("Undeclared or misclassified plugin setting")
        validate_value(fields[key], value)
        if key in secrets and not text(value, 4096):
            raise ValueError("Secret replacement must be nonempty")
    if any(key not in fields or fields[key].type != "secret" for key in clear):
        raise ValueError("Only declared secrets may be cleared")
    for key, source in secret_sources.items():
        if (
            key not in fields
            or fields[key].type != "secret"
            or not isinstance(source, str)
            or source not in SECRET_SOURCES
        ):
            raise ValueError("Invalid secret source selection")
        if source == "environment" and not fields[key].env_var:
            raise ValueError("Environment source requires a declared env_var")
    return values, secrets, clear, secret_sources


class PluginStore:
    def __init__(self, root: Path | None = None) -> None:
        root = root if root is not None else directory()
        self.path = root / "plugin-settings.json"
        self.secrets = SecretStore(root)

    def read(self) -> dict:
        data = read_json(self.path) if self.path.exists() else {"version": 1, "plugins": {}}
        if (
            not isinstance(data, dict)
            or not {"version", "plugins"} <= set(data)
            or set(data) - {"version", "plugins", "instances", "secret_sources", "instance_secret_sources"}
            or type(data["version"]) is not int
            or data["version"] != 1
            or not isinstance(data["plugins"], dict)
        ):
            raise ValueError("Invalid plugin settings schema")
        # Unloaded plugins retain their JSON, but cannot be read/written through API.
        for identity, values in data["plugins"].items():
            if not isinstance(identity, str) or not isinstance(values, dict):
                raise TypeError("Invalid plugin settings record")
        if "instances" in data:
            instances = data["instances"]
            if not isinstance(instances, dict):
                raise ValueError("Invalid plugin settings schema")
            for plugin_id, plugin_instances in instances.items():
                if not isinstance(plugin_id, str) or not isinstance(plugin_instances, dict):
                    raise TypeError("Invalid plugin instance settings record")
                for instance_id, values in plugin_instances.items():
                    if not isinstance(instance_id, str) or not isinstance(values, dict):
                        raise TypeError("Invalid plugin instance settings record")
        if "secret_sources" in data:
            sources = data["secret_sources"]
            if not isinstance(sources, dict):
                raise ValueError("Invalid plugin settings schema")
            for plugin_id, mapping in sources.items():
                if not isinstance(plugin_id, str) or not isinstance(mapping, dict):
                    raise TypeError("Invalid plugin secret_sources record")
                for key, src in mapping.items():
                    if not isinstance(key, str) or src not in SECRET_SOURCES:
                        raise ValueError("Invalid plugin secret_sources value")
        if "instance_secret_sources" in data:
            inst_sources = data["instance_secret_sources"]
            if not isinstance(inst_sources, dict):
                raise ValueError("Invalid plugin settings schema")
            for plugin_id, plugin_instances in inst_sources.items():
                if not isinstance(plugin_id, str) or not isinstance(plugin_instances, dict):
                    raise TypeError("Invalid plugin instance_secret_sources record")
                for instance_id, mapping in plugin_instances.items():
                    if not isinstance(instance_id, str) or not isinstance(mapping, dict):
                        raise TypeError("Invalid plugin instance_secret_sources record")
                    for key, src in mapping.items():
                        if not isinstance(key, str) or src not in SECRET_SOURCES:
                            raise ValueError("Invalid plugin instance_secret_sources value")
        return data

    def get_secret_source(
        self,
        plugin_id: str,
        key: str,
        *,
        instance_id: str | None = None,
    ) -> str | None:
        """Return explicitly persisted credential source ('environment' | 'saved') if any."""
        data = self.read()
        if instance_id is not None:
            inst_src = (
                data.get("instance_secret_sources", {})
                .get(plugin_id, {})
                .get(instance_id, {})
                .get(key)
            )
            if inst_src in SECRET_SOURCES:
                return inst_src
        src = data.get("secret_sources", {}).get(plugin_id, {}).get(key)
        return src if src in SECRET_SOURCES else None

    # --- Two-tier declarative settings helpers for PluginHost ---

    def resolve_tier1(
        self,
        plugin_id: str,
        fields: tuple[SettingField, ...],
    ) -> tuple[dict[str, str | int | bool], dict[str, str]]:
        """Resolve Tier 1 plugin-level non-secret values and secrets."""
        data = self.read()
        stored = data["plugins"].get(plugin_id, {})
        non_secrets: dict[str, str | int | bool] = {
            f.key: f.default for f in fields if f.type != "secret" and f.default is not None
        }
        field_map = {f.key: f for f in fields if f.type != "secret"}
        for key, value in stored.items():
            if key in field_map:
                validate_value(field_map[key], value)
                non_secrets[key] = value
        all_secrets = self.secrets.read()
        stored_sources = data.get("secret_sources", {}).get(plugin_id, {})
        resolved_secrets: dict[str, str] = {}
        for field in fields:
            if field.type != "secret":
                continue
            saved_val = all_secrets.get(_secret_key(plugin_id, field.key))
            if field.env_var:
                status = credential_status_for_field(
                    field,
                    saved_configured=bool(saved_val),
                    stored_source=stored_sources.get(field.key),
                )
                if status["effective"] == "environment":
                    env_val = _env_var_value(field.env_var)
                    if env_val:
                        resolved_secrets[field.key] = env_val
                elif status["effective"] == "saved" and saved_val:
                    resolved_secrets[field.key] = saved_val
            elif saved_val:
                resolved_secrets[field.key] = saved_val
        return non_secrets, resolved_secrets

    def resolve_tier2(
        self,
        plugin_id: str,
        instance_id: str,
        tier1_fields: tuple[SettingField, ...],
        tier2_fields: tuple[SettingField, ...],
    ) -> tuple[dict[str, str | int | bool], dict[str, str]]:
        """Resolve merged Tier 1 + Tier 2 settings & secrets for one plugin instance.

        Tier 2 non-secret values override Tier 1 on matching keys. Tier 2 secrets
        resolve independently and fall back to Tier 1 on matching keys when unset.
        """
        non_secrets, resolved_secrets = self.resolve_tier1(plugin_id, tier1_fields)
        data = self.read()
        stored = data.get("instances", {}).get(plugin_id, {}).get(instance_id, {})
        for field in tier2_fields:
            if field.type != "secret" and field.default is not None and field.key not in non_secrets:
                non_secrets[field.key] = field.default
        field_map = {f.key: f for f in tier2_fields if f.type != "secret"}
        for key, value in stored.items():
            if key in field_map:
                validate_value(field_map[key], value)
                non_secrets[key] = value
        all_secrets = self.secrets.read()
        tier1_secret_keys = {f.key for f in tier1_fields if f.type == "secret"}
        for field in tier2_fields:
            if field.type == "secret":
                inst_val = all_secrets.get(_secret_key(plugin_id, field.key, instance_id))
                if inst_val:
                    resolved_secrets[field.key] = inst_val
                elif field.key not in resolved_secrets and field.key not in tier1_secret_keys:
                    shared_val = all_secrets.get(_secret_key(plugin_id, field.key))
                    if shared_val:
                        resolved_secrets[field.key] = shared_val
        return non_secrets, resolved_secrets

    def view_plugin_fields(
        self,
        plugin_id: str,
        name: str,
        fields: tuple[SettingField, ...],
    ) -> dict:
        """Public masked view of Tier 1 plugin settings (secrets as booleans only)."""
        non_secrets, _ = self.resolve_tier1(plugin_id, fields)
        data = self.read()
        all_secrets = self.secrets.read()
        stored_sources = data.get("secret_sources", {}).get(plugin_id, {})
        saved_map = {
            f.key: bool(all_secrets.get(_secret_key(plugin_id, f.key)))
            for f in fields
            if f.type == "secret"
        }
        return {
            "id": plugin_id,
            "name": name,
            "fields": [asdict(f) for f in fields],
            "values": {f.key: non_secrets[f.key] for f in fields if f.type != "secret" and f.key in non_secrets},
            "secrets": saved_map,
            "credential_status": {
                f.key: credential_status_for_field(
                    f,
                    saved_configured=saved_map[f.key],
                    stored_source=stored_sources.get(f.key),
                )
                for f in fields
                if f.type == "secret"
            },
        }

    def view_instance_fields(
        self,
        plugin_id: str,
        instance_id: str,
        tier1_fields: tuple[SettingField, ...],
        tier2_fields: tuple[SettingField, ...],
    ) -> dict:
        """Public masked view of Tier 2 instance settings (secrets as booleans only)."""
        non_secrets, resolved_secrets = self.resolve_tier2(
            plugin_id, instance_id, tier1_fields, tier2_fields
        )
        return {
            "plugin_id": plugin_id,
            "instance_id": instance_id,
            "fields": [asdict(f) for f in tier2_fields],
            "values": {
                f.key: non_secrets[f.key] for f in tier2_fields if f.type != "secret" and f.key in non_secrets
            },
            "secrets": {f.key: bool(resolved_secrets.get(f.key)) for f in tier2_fields if f.type == "secret"},
        }

    def save_plugin_fields(
        self,
        plugin_id: str,
        name: str,
        fields: tuple[SettingField, ...],
        body: object,
    ) -> dict:
        """Validate and atomically persist Tier 1 plugin settings & mode-0600 secrets."""
        if not ID.fullmatch(plugin_id):
            raise ValueError("Invalid plugin ID")
        validate_setting_fields(fields, min_fields=0, max_fields=32)
        field_map = {f.key: f for f in fields}
        values, secrets, clear, secret_sources = _parse_update_body(field_map, body)
        with locked(self.path):
            data = self.read()
            cur_values, _ = self.resolve_tier1(plugin_id, fields)
            all_secrets = self.secrets.read()
            next_sources = {**data.get("secret_sources", {}).get(plugin_id, {}), **secret_sources}
            effective_values = {**cur_values, **values}
            for field in fields:
                if not field.required:
                    continue
                if field.type == "secret":
                    saved_now = (
                        field.key in secrets
                        or (
                            field.key not in clear
                            and bool(all_secrets.get(_secret_key(plugin_id, field.key)))
                        )
                    )
                    status = credential_status_for_field(
                        field,
                        saved_configured=saved_now,
                        stored_source=next_sources.get(field.key),
                    )
                    if status["effective"] == "none":
                        raise ValueError("Required setting unavailable")
                elif field.key not in effective_values or effective_values[field.key] == "":
                    raise ValueError("Required setting unavailable")
            self.secrets.change(
                {_secret_key(plugin_id, k): v for k, v in secrets.items()},
                [_secret_key(plugin_id, k) for k in clear],
            )
            data["plugins"][plugin_id] = {**data["plugins"].get(plugin_id, {}), **values}
            if next_sources:
                data.setdefault("secret_sources", {})[plugin_id] = next_sources
            write_json(self.path, data)
        return self.view_plugin_fields(plugin_id, name, fields)

    def save_instance_fields(
        self,
        plugin_id: str,
        instance_id: str,
        tier1_fields: tuple[SettingField, ...],
        tier2_fields: tuple[SettingField, ...],
        body: object,
    ) -> dict:
        """Validate and atomically persist Tier 2 instance settings & mode-0600 secrets."""
        if not ID.fullmatch(plugin_id) or not ID.fullmatch(instance_id):
            raise ValueError("Invalid plugin or instance ID")
        validate_setting_fields(tier2_fields, min_fields=0, max_fields=32)
        field_map = {f.key: f for f in tier2_fields}
        values, secrets, clear, secret_sources = _parse_update_body(field_map, body)
        for key, value in values.items():
            if field_map[key].type == "agent_target" and value == instance_id:
                raise ValueError("Agent cannot target itself")
        with locked(self.path):
            data = self.read()
            cur_values, cur_secrets = self.resolve_tier2(
                plugin_id, instance_id, tier1_fields, tier2_fields
            )
            effective = {**cur_values, **cur_secrets, **values, **secrets}
            for key in clear:
                effective.pop(key, None)
            for field in tier2_fields:
                if field.required and (field.key not in effective or effective[field.key] == ""):
                    raise ValueError("Required setting unavailable")
            self.secrets.change(
                {_secret_key(plugin_id, k, instance_id): v for k, v in secrets.items()},
                [_secret_key(plugin_id, k, instance_id) for k in clear],
            )
            instances = data.setdefault("instances", {})
            plugin_instances = instances.setdefault(plugin_id, {})
            plugin_instances[instance_id] = {**plugin_instances.get(instance_id, {}), **values}
            if secret_sources:
                inst_sources = data.setdefault("instance_secret_sources", {}).setdefault(plugin_id, {})
                inst_sources[instance_id] = {**inst_sources.get(instance_id, {}), **secret_sources}
            write_json(self.path, data)
        return self.view_instance_fields(plugin_id, instance_id, tier1_fields, tier2_fields)
