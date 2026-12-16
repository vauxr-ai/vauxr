"""Plugin-declared settings contract, independent of package distribution.

A loaded plugin explicitly calls register(PluginSettings(...)) or declares
fields on its PluginManifest. Merely appearing in the downloadable package
catalog does not register server settings. Consumers use PluginStore.values(id)
or two-tier PluginStore helpers internally; HTTP and public views mask secrets.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from pathlib import Path

from aiohttp import web

from vauxr.config_files import locked, read_json, write_json
from vauxr.settings.providers import ID, SecretStore, directory, text

SETTING_FIELD_TYPES = frozenset(
    {"string", "integer", "boolean", "secret", "model_profile", "agent_target"}
)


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


@dataclass(frozen=True)
class PluginSettings:
    id: str
    name: str
    fields: tuple[SettingField, ...]


_registered: dict[str, PluginSettings] = {}


def validate_value(field: SettingField, value: object) -> None:
    if field.type == "boolean":
        valid = type(value) is bool
    elif field.type == "integer":
        valid = type(value) is int
    elif field.type == "model_profile":
        valid = isinstance(value, str) and (value == "" or bool(ID.fullmatch(value)))
    elif field.type == "agent_target":
        valid = isinstance(value, str) and len(value) <= 200 and not any(ord(c) < 32 for c in value)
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
            or not isinstance(field.choices, tuple)
            or len(field.choices) > 64
            or len(set(field.choices)) != len(field.choices)
            or any(not text(choice) for choice in field.choices)
            or (field.choices and field.type != "string")
            or (field.type == "secret" and field.default is not None)
            or any(type(bound) is not int for bound in (field.min, field.max) if bound is not None)
            or (field.type != "integer" and (field.min is not None or field.max is not None))
            or (field.min is not None and field.max is not None and field.min > field.max)
        ):
            raise ValueError("Invalid plugin field declaration")
        if field.default is not None:
            validate_value(field, field.default)
        seen.add(field.key)


def register(schema: PluginSettings) -> None:
    """Register an immutable declaration once for this process, before use.

    Package catalog presence does not call this function. Secret fields cannot
    carry defaults; their values belong in the separate private store.
    """
    if (
        not ID.fullmatch(schema.id)
        or not text(schema.name)
        or schema.id in _registered
    ):
        raise ValueError("Invalid or duplicate plugin settings registration")
    try:
        validate_setting_fields(schema.fields, min_fields=1, max_fields=32)
    except ValueError as err:
        raise ValueError("Invalid plugin field declaration") from err
    _registered[schema.id] = schema


def _secret_key(plugin_id: str, key: str, instance_id: str | None = None) -> str:
    if instance_id is None:
        return f"plugin:{plugin_id}:{key}"
    return f"plugin:{plugin_id}:instance:{instance_id}:{key}"


def _parse_update_body(
    fields: dict[str, SettingField],
    body: object,
) -> tuple[dict[str, str | int | bool], dict[str, str], list[str]]:
    if not isinstance(body, dict) or body.keys() - {"values", "secrets", "clear_secrets"}:
        raise ValueError("Unknown plugin settings fields")
    values, secrets, clear = (
        body.get("values", {}),
        body.get("secrets", {}),
        body.get("clear_secrets", []),
    )
    if (
        not isinstance(values, dict)
        or not isinstance(secrets, dict)
        or not isinstance(clear, list)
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
    return values, secrets, clear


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
            or set(data) - {"version", "plugins", "instances"}
            or type(data["version"]) is not int
            or data["version"] != 1
            or not isinstance(data["plugins"], dict)
        ):
            raise ValueError("Invalid plugin settings schema")
        # Unloaded plugins retain their JSON, but cannot be read/written through API.
        for identity, values in data["plugins"].items():
            if not isinstance(identity, str) or not isinstance(values, dict):
                raise TypeError("Invalid plugin settings record")
            if identity in _registered:
                fields = {f.key: f for f in _registered[identity].fields if f.type != "secret"}
                for key, value in values.items():
                    if key not in fields:
                        raise ValueError("Undeclared persisted plugin field")
                    validate_value(fields[key], value)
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
        return data

    def values(self, identity: str) -> dict:
        schema = _registered.get(identity)
        if schema is None:
            raise ValueError("Plugin settings unavailable")
        result = {f.key: f.default for f in schema.fields if f.default is not None}
        result.update(self.read()["plugins"].get(identity, {}))
        secrets = self.secrets.read()
        for field in schema.fields:
            if field.type == "secret" and (value := secrets.get(_secret_key(identity, field.key))):
                result[field.key] = value
        return result

    def view(self) -> dict:
        rows = []
        for schema in _registered.values():
            values = self.values(schema.id)
            rows.append(
                {
                    "id": schema.id,
                    "name": schema.name,
                    "fields": [asdict(f) for f in schema.fields],
                    "values": {
                        f.key: values[f.key] for f in schema.fields if f.type != "secret" and f.key in values
                    },
                    "secrets": {f.key: bool(values.get(f.key)) for f in schema.fields if f.type == "secret"},
                }
            )
        return {"plugins": rows}

    def save(self, identity: str, body: object) -> dict:
        schema = _registered.get(identity)
        if schema is None:
            raise ValueError("Plugin settings unavailable")
        fields = {f.key: f for f in schema.fields}
        values, secrets, clear = _parse_update_body(fields, body)
        with locked(self.path):
            data = self.read()
            effective = {**self.values(identity), **values, **secrets}
            for key in clear:
                effective.pop(key, None)
            for field in schema.fields:
                if field.required and (field.key not in effective or effective[field.key] == ""):
                    raise ValueError("Required setting unavailable")
            self.secrets.change(
                {_secret_key(identity, k): v for k, v in secrets.items()},
                [_secret_key(identity, k) for k in clear],
            )
            data["plugins"][identity] = {**data["plugins"].get(identity, {}), **values}
            write_json(self.path, data)
        return self.view()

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
        resolved_secrets: dict[str, str] = {}
        for field in fields:
            if field.type == "secret" and (val := all_secrets.get(_secret_key(plugin_id, field.key))):
                resolved_secrets[field.key] = val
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
        for field in tier2_fields:
            if field.type == "secret":
                inst_val = all_secrets.get(_secret_key(plugin_id, field.key, instance_id))
                if inst_val:
                    resolved_secrets[field.key] = inst_val
                elif field.key not in resolved_secrets:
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
        non_secrets, resolved_secrets = self.resolve_tier1(plugin_id, fields)
        return {
            "id": plugin_id,
            "name": name,
            "fields": [asdict(f) for f in fields],
            "values": {f.key: non_secrets[f.key] for f in fields if f.type != "secret" and f.key in non_secrets},
            "secrets": {f.key: bool(resolved_secrets.get(f.key)) for f in fields if f.type == "secret"},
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
        values, secrets, clear = _parse_update_body(field_map, body)
        with locked(self.path):
            data = self.read()
            cur_values, cur_secrets = self.resolve_tier1(plugin_id, fields)
            effective = {**cur_values, **cur_secrets, **values, **secrets}
            for key in clear:
                effective.pop(key, None)
            for field in fields:
                if field.required and (field.key not in effective or effective[field.key] == ""):
                    raise ValueError("Required setting unavailable")
            self.secrets.change(
                {_secret_key(plugin_id, k): v for k, v in secrets.items()},
                [_secret_key(plugin_id, k) for k in clear],
            )
            data["plugins"][plugin_id] = {**data["plugins"].get(plugin_id, {}), **values}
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
        values, secrets, clear = _parse_update_body(field_map, body)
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
            write_json(self.path, data)
        return self.view_instance_fields(plugin_id, instance_id, tier1_fields, tier2_fields)


Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


def attach_plugin_settings(app: web.Application, boundary: Callable[[Handler], Handler]) -> None:
    from vauxr.web.owner import session_principal

    async def handle(request: web.Request) -> web.Response:
        if session_principal(request) is None:
            return web.json_response({"error": "unauthorized"}, status=401)
        try:
            if request.query_string:
                raise ValueError
            store = PluginStore()
            result = (
                store.view()
                if request.method == "GET"
                else store.save(request.match_info["plugin_id"], await request.json())
            )
            return web.json_response(result, headers={"Cache-Control": "no-store"})
        except (ValueError, TypeError, KeyError):
            return web.json_response(
                {"error": "Invalid plugin settings. Check declared fields and refresh before retrying."},
                status=400,
            )
        except OSError:
            return web.json_response({"error": "Settings storage unavailable."}, status=503)

    app.router.add_get("/api/settings/plugins", boundary(handle))
    app.router.add_put("/api/settings/plugins/{plugin_id}", boundary(handle))
