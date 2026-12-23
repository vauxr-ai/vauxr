import json

import pytest

from vauxr.plugins.settings import PluginStore, SettingField, validate_setting_fields


def fields() -> tuple[SettingField, ...]:
    return (
        SettingField("enabled", "Enabled", "boolean", default=False),
        SettingField("attempts", "Attempts", "integer", default=2, min=1, max=5),
        SettingField("mode", "Mode", "string", choices=("quiet", "normal"), default="quiet"),
        SettingField("token", "Credential", "secret"),
    )


def test_field_schema_validation_rejects_secret_defaults():
    validate_setting_fields(fields())
    with pytest.raises(ValueError):
        validate_setting_fields((SettingField("secret", "Secret", "secret", default="leaked"),))


def test_persist_restart_mask_update_clear(tmp_path):
    declared = fields()
    store = PluginStore(tmp_path)
    result = store.save_plugin_fields(
        "test-plugin",
        "Test plugin",
        declared,
        {"values": {"enabled": True}, "secrets": {"token": "private-plugin-token"}},
    )
    assert result["secrets"] == {"token": True}
    assert "private-plugin-token" not in json.dumps(result)
    assert "private-plugin-token" not in store.path.read_text()
    values, secrets = PluginStore(tmp_path).resolve_tier1("test-plugin", declared)
    assert values["enabled"] is True
    assert secrets["token"] == "private-plugin-token"

    store.save_plugin_fields("test-plugin", "Test plugin", declared, {"values": {"attempts": 3}})
    _, secrets = store.resolve_tier1("test-plugin", declared)
    assert secrets["token"] == "private-plugin-token"

    store.save_plugin_fields("test-plugin", "Test plugin", declared, {"clear_secrets": ["token"]})
    _, secrets = store.resolve_tier1("test-plugin", declared)
    assert "token" not in secrets


@pytest.mark.parametrize(
    "body",
    [
        {"values": {"unknown": "x"}},
        {"values": {"attempts": True}},
        {"values": {"enabled": 1}},
        {"values": {"attempts": 99}},
        {"values": {"mode": "invented"}},
        {"values": {"token": "leak"}},
        {"secrets": {"enabled": "leak"}},
        {"secrets": {"token": ""}},
        {"clear_secrets": ["enabled"]},
        {"secrets": {"token": "x"}, "clear_secrets": ["token"]},
        {"values": {"token": "x"}, "secrets": {"token": "x"}},
        {"extra": True},
    ],
)
def test_invalid_updates_do_not_mutate(tmp_path, body):
    declared = fields()
    store = PluginStore(tmp_path)
    store.save_plugin_fields("test-plugin", "Test plugin", declared, {"values": {"enabled": True}})
    previous = store.path.read_bytes(), store.secrets.path.read_bytes()
    with pytest.raises(ValueError):
        store.save_plugin_fields("test-plugin", "Test plugin", declared, body)
    assert previous == (store.path.read_bytes(), store.secrets.path.read_bytes())


def test_required_secret_and_invalid_plugin_id(tmp_path):
    required = (SettingField("key", "Key", "secret", required=True),)
    store = PluginStore(tmp_path)
    with pytest.raises(ValueError):
        store.save_plugin_fields("required", "Required", required, {"values": {}})
    store.save_plugin_fields("required", "Required", required, {"secrets": {"key": "configured"}})
    with pytest.raises(ValueError):
        store.save_plugin_fields("required", "Required", required, {"clear_secrets": ["key"]})
    with pytest.raises(ValueError):
        store.save_plugin_fields("../bad", "Bad", required, {})
