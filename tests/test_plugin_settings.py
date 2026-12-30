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


def test_env_var_field_validation():
    validate_setting_fields(
        (SettingField("api_key", "API Key", "secret", env_var="OPENAI_API_KEY"),)
    )
    with pytest.raises(ValueError):
        validate_setting_fields(
            (SettingField("endpoint", "Endpoint", "string", env_var="OPENAI_API_KEY"),)
        )
    with pytest.raises(ValueError):
        validate_setting_fields(
            (SettingField("api_key", "API Key", "secret", env_var="lowercase_invalid"),)
        )


def test_credential_status_and_secret_source_selection(tmp_path, monkeypatch):
    declared = (SettingField("api_key", "API Key", "secret", env_var="DEMO_PLUGIN_KEY"),)
    store = PluginStore(tmp_path)
    monkeypatch.delenv("DEMO_PLUGIN_KEY", raising=False)

    # Neither saved nor env configured -> default source "saved", effective "none"
    view = store.view_plugin_fields("demo", "Demo", declared)
    assert view["credential_status"]["api_key"] == {
        "env_var": "DEMO_PLUGIN_KEY",
        "env_configured": False,
        "saved_configured": False,
        "source": "saved",
        "effective": "none",
    }

    # Only env configured -> default source "environment", effective "environment"
    monkeypatch.setenv("DEMO_PLUGIN_KEY", "env-secret-value-123")
    view = store.view_plugin_fields("demo", "Demo", declared)
    assert view["credential_status"]["api_key"] == {
        "env_var": "DEMO_PLUGIN_KEY",
        "env_configured": True,
        "saved_configured": False,
        "source": "environment",
        "effective": "environment",
    }
    assert "env-secret-value-123" not in json.dumps(view)
    _, resolved = store.resolve_tier1("demo", declared)
    assert resolved["api_key"] == "env-secret-value-123"

    # Save a server credential -> default switches to "saved"
    view = store.save_plugin_fields(
        "demo",
        "Demo",
        declared,
        {"secrets": {"api_key": "saved-secret-value-456"}},
    )
    assert view["credential_status"]["api_key"]["source"] == "saved"
    assert view["credential_status"]["api_key"]["effective"] == "saved"
    assert view["credential_status"]["api_key"]["env_configured"] is True
    assert view["credential_status"]["api_key"]["saved_configured"] is True
    assert "saved-secret-value-456" not in json.dumps(view)
    _, resolved = store.resolve_tier1("demo", declared)
    assert resolved["api_key"] == "saved-secret-value-456"

    # Explicitly select "environment" while saved key still exists
    view = store.save_plugin_fields(
        "demo",
        "Demo",
        declared,
        {"secret_sources": {"api_key": "environment"}},
    )
    assert view["credential_status"]["api_key"]["source"] == "environment"
    assert view["credential_status"]["api_key"]["effective"] == "environment"
    assert view["credential_status"]["api_key"]["saved_configured"] is True
    _, resolved = store.resolve_tier1("demo", declared)
    assert resolved["api_key"] == "env-secret-value-123"

    # If env var is removed while source is explicitly "environment", effective is "none"
    monkeypatch.delenv("DEMO_PLUGIN_KEY", raising=False)
    view = store.view_plugin_fields("demo", "Demo", declared)
    assert view["credential_status"]["api_key"]["source"] == "environment"
    assert view["credential_status"]["api_key"]["effective"] == "none"
    _, resolved = store.resolve_tier1("demo", declared)
    assert "api_key" not in resolved

    # Explicitly select "saved" with env var set -> uses saved key only
    monkeypatch.setenv("DEMO_PLUGIN_KEY", "env-secret-value-123")
    view = store.save_plugin_fields(
        "demo",
        "Demo",
        declared,
        {"secret_sources": {"api_key": "saved"}},
    )
    assert view["credential_status"]["api_key"]["source"] == "saved"
    assert view["credential_status"]["api_key"]["effective"] == "saved"
    _, resolved = store.resolve_tier1("demo", declared)
    assert resolved["api_key"] == "saved-secret-value-456"

    # Clear saved secret while source is explicitly "saved" -> effective is "none" (no silent env fallback)
    view = store.save_plugin_fields("demo", "Demo", declared, {"clear_secrets": ["api_key"]})
    assert view["credential_status"]["api_key"]["source"] == "saved"
    assert view["credential_status"]["api_key"]["effective"] == "none"
    _, resolved = store.resolve_tier1("demo", declared)
    assert "api_key" not in resolved


def test_resolve_openai_api_key_honors_explicit_source(tmp_path, monkeypatch):
    from vauxr.plugins.speech.openai.auth import resolve_openai_api_key
    from vauxr.plugins.speech.openai.plugin import MANIFEST as OPENAI_MANIFEST

    store = PluginStore(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "env-openai-key")
    # Default with only env set -> env key
    assert resolve_openai_api_key(root=tmp_path) == "env-openai-key"

    # Save Tier 1 key -> saved key wins by default
    store.save_plugin_fields(
        "openai",
        OPENAI_MANIFEST.name,
        OPENAI_MANIFEST.settings_fields,
        {"secrets": {"api_key": "saved-openai-key"}},
    )
    assert resolve_openai_api_key(root=tmp_path) == "saved-openai-key"

    # Explicitly pick environment -> env key wins over saved key
    store.save_plugin_fields(
        "openai",
        OPENAI_MANIFEST.name,
        OPENAI_MANIFEST.settings_fields,
        {"secret_sources": {"api_key": "environment"}},
    )
    assert resolve_openai_api_key(root=tmp_path) == "env-openai-key"

    # Explicitly pick saved, then clear saved -> returns None even though env is set
    store.save_plugin_fields(
        "openai",
        OPENAI_MANIFEST.name,
        OPENAI_MANIFEST.settings_fields,
        {"secret_sources": {"api_key": "saved"}, "clear_secrets": ["api_key"]},
    )
    assert resolve_openai_api_key(root=tmp_path) is None
