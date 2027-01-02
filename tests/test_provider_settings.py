"""Persistent settings contracts, credential isolation and owner boundaries."""

import json
import os

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from tests.auth_helpers import owner_headers
from vauxr.config import reset_config
from vauxr.settings.http import discover_profile
from vauxr.settings.providers import ProviderStore, SecretStore, resolve_profile
from vauxr.web.server import make_http_app


def profile(**patch):
    return {
        "name": "Shared OpenAI",
        "provider": "openai",
        "endpoint": "https://api.openai.com",
        "model": "test-model",
        "auth": "inline",
        **patch,
    }


def test_profile_secret_lifecycle_restart_and_env(tmp_path, monkeypatch, caplog):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    store = ProviderStore(tmp_path)
    result = store.save("shared", profile(credential="private-test-key"))
    assert result["profiles"][0]["credential_configured"] is True
    assert "private-test-key" not in json.dumps(result)
    assert "private-test-key" not in store.path.read_text()
    assert os.stat(tmp_path / "settings-secrets.json").st_mode & 0o777 == 0o600
    assert resolve_profile("shared", tmp_path) == {
        "provider": "openai",
        "endpoint": "https://api.openai.com",
        "model": "test-model",
        "api_key": "private-test-key",
    }
    store.save("shared", profile(name="Renamed"))
    assert resolve_profile("shared", tmp_path)["api_key"] == "private-test-key"
    store.save("shared", profile(clear_credential=True))
    with pytest.raises(ValueError, match="not configured"):
        resolve_profile("shared", tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "environment-test-key")
    store.save("shared", profile(auth="environment"))
    assert resolve_profile("shared", tmp_path)["api_key"] == "environment-test-key"
    assert "environment-test-key" not in json.dumps(store.view())
    assert "private-test-key" not in caplog.text


@pytest.mark.parametrize(
    "patch",
    [
        {"credential": "", "clear_credential": True},
        {"credential": "x", "clear_credential": True},
        {"clear_credential": "yes"},
        {"endpoint": "https://attacker.example"},
        {"extra": 1},
        {"auth": "unknown"},
        {"model": ""},
        {"credential": "x\nheader"},
    ],
)
def test_profile_rejects_invalid_without_mutation(tmp_path, patch):
    store = ProviderStore(tmp_path)
    store.save("shared", profile(credential="retained"))
    previous = store.path.read_bytes(), store.secrets.path.read_bytes()
    with pytest.raises(ValueError):
        store.save("shared", profile(**patch))
    assert previous == (store.path.read_bytes(), store.secrets.path.read_bytes())


@pytest.mark.parametrize(
    "endpoint", ["http://ollama.local:11434", "http://192.168.1.9:11434", "https://[::1]:11434/base"]
)
def test_local_and_lan_ollama(tmp_path, endpoint):
    store = ProviderStore(tmp_path)
    store.save("local", profile(provider="ollama", endpoint=endpoint, auth="none"))
    assert resolve_profile("local", tmp_path)["endpoint"] == endpoint
    assert resolve_profile("local", tmp_path)["api_key"] is None


@pytest.mark.parametrize(
    "endpoint",
    [
        "file:///tmp/key",
        "http://user:secret@host",
        "http://host?q=secret",
        "http://host/#key",
        "http://host:999999",
    ],
)
def test_reject_credential_bearing_or_invalid_endpoints(tmp_path, endpoint):
    with pytest.raises(ValueError):
        ProviderStore(tmp_path).save("local", profile(provider="ollama", endpoint=endpoint, auth="none"))


@pytest.fixture
async def settings_client(monkeypatch, tmp_path):
    monkeypatch.setenv("VAUXR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OWNER_HTTPS_ORIGIN", "https://owner.example")
    monkeypatch.setenv("OWNER_TRUSTED_PROXIES", "127.0.0.1/32")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    reset_config()
    async with TestClient(TestServer(make_http_app())) as client:
        yield client
    reset_config()


async def test_owner_csrf_masking_and_real_tts_resolution(settings_client, caplog):
    client = settings_client
    for path in ("/api/settings/providers", "/api/settings/speech"):
        assert (await client.get(path)).status == 401
    headers = owner_headers(client)
    path = "/api/settings/providers/profiles/shared"
    assert (
        await client.put(
            path,
            json=profile(credential="hidden"),
            headers={k: v for k, v in headers.items() if k != "X-CSRF-Token"},
        )
    ).status == 403
    response = await client.put(path, json=profile(credential="hidden"), headers=headers)
    assert response.status == 200
    assert "hidden" not in await response.text()
    response = await client.put(
        "/api/settings/providers/speech-auth",
        json={"backend_id": "openai-tts", "profile_id": "shared"},
        headers=headers,
    )
    assert response.status == 200
    from vauxr.plugins.speech.openai.client import _headers
    from vauxr.speech.store import get_store

    assert _headers(get_store().backends["openai-tts"])["Authorization"] == "Bearer hidden"
    assert (
        await client.put(
            "/api/settings/providers/speech-auth",
            json={"backend_id": "openai-live", "profile_id": "shared"},
            headers=headers,
        )
    ).status == 200
    assert _headers(get_store().backends["openai-live"])["Authorization"] == "Bearer hidden"
    assert (
        await client.put(
            "/api/settings/providers/speech-auth",
            json={"backend_id": "piper", "profile_id": "shared"},
            headers=headers,
        )
    ).status == 400
    assert "hidden" not in caplog.text


async def test_speech_registry_edit_validates_references_and_preserves_policies(settings_client):
    client = settings_client
    headers = owner_headers(client)
    before = await (await client.get("/api/settings/speech", headers=headers)).json()
    piper = next(b for b in before["providers"] if b["id"] == "piper")
    from vauxr.speech.store import get_store

    original = json.loads(get_store().path.read_text())
    bad = {**piper, "voices": ["unreferenced"]}
    assert (await client.put("/api/settings/speech/piper", json=bad, headers=headers)).status == 400
    assert json.loads(get_store().path.read_text()) == original
    good = {**piper, "host": "my-piper.local"}
    assert (await client.put("/api/settings/speech/piper", json=good, headers=headers)).status == 200
    saved = json.loads(get_store().path.read_text())
    assert {k: v for k, v in saved.items() if k != "providers"} == {
        k: v for k, v in original.items() if k != "providers"
    }
    assert (
        await client.put("/api/settings/speech/piper", json={**good, "kind": "stt"}, headers=headers)
    ).status == 400


async def test_model_discovery_metadata_only_no_redirects(settings_client):
    calls = []

    async def tags(request):
        calls.append(request.path)
        return web.json_response({"models": [{"name": "local-model"}, {"name": "local-model"}]})

    app = web.Application()
    app.router.add_get("/api/tags", tags)
    async with TestServer(app) as upstream:
        ProviderStore().save(
            "local", profile(provider="ollama", endpoint=str(upstream.make_url("")).rstrip("/"), auth="none")
        )
        result = await discover_profile("local")
        assert result == {
            "models": ["local-model"],
            "discovered": [{"id": "local-model", "kind": "llm", "voices": []}],
            "source": "ollama-tags",
        }
        assert calls == ["/api/tags"]


def test_secret_store_atomic_replacement_failure_preserves_old(tmp_path, monkeypatch):
    store = SecretStore(tmp_path)
    store.change({"provider:test": "old"}, [])

    def fail(*_):
        raise OSError("synthetic failure")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError):
        store.change({"provider:test": "new"}, [])
    assert store.read() == {"provider:test": "old"}
    assert not list(tmp_path.glob(".settings-secrets-*"))



async def test_add_deployment_and_active_edit_conflict(settings_client, monkeypatch):
    from types import SimpleNamespace

    from vauxr.devices import registry
    from vauxr.speech.store import get_store

    client = settings_client
    headers = owner_headers(client)
    new = {
        "id": "household-stt",
        "kind": "stt",
        "adapter": "wyoming",
        "model": "household",
        "host": "speech.local",
        "port": 10300,
        "voices": [],
    }
    assert (await client.put("/api/settings/speech/household-stt", json=new, headers=headers)).status == 200
    assert get_store().backends["household-stt"].host == "speech.local"
    device = SimpleNamespace(id="test-active", state="listening")
    monkeypatch.setattr(registry, "get_all", lambda: [device])
    monkeypatch.setattr(registry, "get", lambda _: device)
    original = get_store().path.read_bytes()
    from dataclasses import asdict

    selected = asdict(get_store().resolve().stt)
    selected["host"] = "new-host.local"
    response = await client.put("/api/settings/speech/" + selected["id"], json=selected, headers=headers)
    assert response.status == 409
    assert get_store().path.read_bytes() == original


async def test_wyoming_describe_returns_suggestions_without_saving(settings_client):
    import asyncio
    from dataclasses import asdict

    from vauxr.settings.http import discover_speech
    from vauxr.speech.store import get_store
    from vauxr.plugins.speech.wyoming.protocol import WyomingEvent, encode_event

    async def peer(reader, writer):
        await reader.readline()
        writer.write(
            encode_event(WyomingEvent("info", {"tts": [{"voices": [{"name": "discovered-voice"}]}]}))
        )
        await writer.drain()
        writer.close()

    async with await asyncio.start_server(peer, "127.0.0.1", 0) as server:
        backend = asdict(get_store().backends["piper"])
        backend.update(host="127.0.0.1", port=server.sockets[0].getsockname()[1], voices=list(backend["voices"]))
        from vauxr.settings.http import save_backend

        save_backend("piper", backend)
        original = get_store().path.read_bytes()
        result = await discover_speech("piper")
        assert result["voices"] == ["discovered-voice"]
        assert get_store().path.read_bytes() == original


async def test_openai_custom_endpoint_profile_binding_and_hush_discovery(settings_client, monkeypatch):
    from vauxr.plugins.speech.openai.client import _headers
    from vauxr.settings.http import discover_speech
    from vauxr.speech.store import get_store

    monkeypatch.setenv("OPENAI_API_KEY", "secret-openai-env-key")
    client = settings_client
    headers = owner_headers(client)

    async def hush_models(request):
        if request.headers.get("Authorization") != "Bearer hush-secret-token":
            return web.json_response({"error": "unauthorized"}, status=401)
        return web.json_response(
            {
                "object": "list",
                "data": [
                    {
                        "id": "kokoro-82m",
                        "object": "model",
                        "kind": "tts",
                        "sample_rate": 24000,
                        "voices": ["af_heart", "af_bella"],
                        "voice_aliases": {"alloy": "af_heart", "nova": "af_bella"},
                    },
                    {
                        "id": "whisper-large-v3-turbo",
                        "object": "model",
                        "kind": "stt",
                        "sample_rate": 16000,
                        "voices": [],
                        "voice_aliases": {},
                    },
                ],
            }
        )

    upstream_app = web.Application()
    upstream_app.router.add_get("/v1/models", hush_models)
    async with TestServer(upstream_app) as hush:
        endpoint = f"http://127.0.0.1:{hush.port}"

        # Reject environment auth on custom OpenAI endpoint (protects OPENAI_API_KEY)
        bad_profile = {
            "name": "Bad Hush",
            "provider": "openai",
            "endpoint": endpoint,
            "model": "kokoro-82m",
            "auth": "environment",
        }
        assert (
            await client.put("/api/settings/providers/profiles/hush", json=bad_profile, headers=headers)
        ).status == 400

        # Save valid inline openai profile for custom endpoint
        hush_profile = {
            "name": "Vauxr Hush",
            "provider": "openai",
            "endpoint": endpoint,
            "model": "kokoro-82m",
            "auth": "inline",
            "credential": "hush-secret-token",
        }
        r_prof = await client.put("/api/settings/providers/profiles/hush", json=hush_profile, headers=headers)
        assert r_prof.status == 200
        assert "hush-secret-token" not in await r_prof.text()

        # Create hush-stt and hush-tts deployments using the single openai adapter
        hush_stt = {
            "id": "hush-stt",
            "kind": "stt",
            "adapter": "openai",
            "model": "whisper-large-v3-turbo",
            "host": "127.0.0.1",
            "port": hush.port,
            "voices": [],
        }
        hush_tts = {
            "id": "hush-tts",
            "kind": "tts",
            "adapter": "openai",
            "model": "kokoro-82m",
            "host": "127.0.0.1",
            "port": hush.port,
            "voices": ["af_heart", "nova"],
        }
        assert (await client.put("/api/settings/speech/hush-stt", json=hush_stt, headers=headers)).status == 200
        assert (await client.put("/api/settings/speech/hush-tts", json=hush_tts, headers=headers)).status == 200

        # Bind Hush profile to both hush-stt and hush-tts
        for bid in ("hush-stt", "hush-tts"):
            assert (
                await client.put(
                    "/api/settings/providers/speech-auth",
                    json={"backend_id": bid, "profile_id": "hush"},
                    headers=headers,
                )
            ).status == 200
            assert _headers(get_store().backends[bid])["Authorization"] == "Bearer hush-secret-token"

        # Discover models & voices filtered by kind from /v1/models
        stt_disc = await discover_speech("hush-stt")
        assert stt_disc == {"models": ["whisper-large-v3-turbo"], "voices": [], "source": "openai-models"}

        tts_disc = await discover_speech("hush-tts")
        assert tts_disc == {
            "models": ["kokoro-82m"],
            "voices": ["af_bella", "af_heart", "alloy", "nova"],
            "source": "openai-models",
        }


def test_dynamic_provider_spec_registration_and_no_core_provider_hardcoding(tmp_path, monkeypatch):
    from pathlib import Path
    import vauxr.settings.providers as providers_mod
    from vauxr.settings.providers import ProviderSpec, register_provider_spec

    monkeypatch.setattr(providers_mod, "_registered_specs", dict(providers_mod._registered_specs))
    register_provider_spec(
        ProviderSpec(
            id="acme",
            allowed_auth=frozenset({"none", "environment", "inline"}),
            env_var="ACME_TEST_API_KEY",
            default_endpoint="https://api.acme.example",
            require_auth_on_default_endpoint=True,
            restrict_env_auth_to_default_endpoint=True,
        )
    )
    store = ProviderStore(tmp_path)
    # Reject auth=none on default endpoint
    with pytest.raises(ValueError):
        store.save(
            "acme-default",
            {
                "name": "Acme",
                "provider": "acme",
                "endpoint": "https://api.acme.example",
                "model": "acme-1",
                "auth": "none",
            },
        )
    # Reject auth=environment on custom endpoint
    with pytest.raises(ValueError):
        store.save(
            "acme-custom",
            {
                "name": "Acme Custom",
                "provider": "acme",
                "endpoint": "https://selfhosted.acme.example",
                "model": "acme-1",
                "auth": "environment",
            },
        )
    # Environment auth on default endpoint uses the spec's env_var dynamically
    monkeypatch.setenv("ACME_TEST_API_KEY", "acme-env-secret")
    view = store.save(
        "acme-default",
        {
            "name": "Acme",
            "provider": "acme",
            "endpoint": "https://api.acme.example",
            "model": "acme-1",
            "auth": "environment",
        },
    )
    assert "acme" in view["capabilities"]["providers"]
    assert view["capabilities"]["environment_configured"]["acme"] is True
    assert resolve_profile("acme-default", tmp_path)["api_key"] == "acme-env-secret"

    # Guardrail: core realtime live.py remains free of hardcoded provider names
    repo_root = Path(__file__).resolve().parents[1]
    live_source = (repo_root / "src/vauxr/realtime/live.py").read_text(encoding="utf-8")
    for forbidden in ("openai", "OPENAI_API_KEY", "api.openai.com", "gpt-live", "ollama"):
        assert forbidden not in live_source.lower() and forbidden not in live_source, (
            f"Found hardcoded {forbidden!r} in core file src/vauxr/realtime/live.py"
        )


async def test_builtin_provider_specs_payload_and_plugin_merging(settings_client, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-env-canary")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

    headers = owner_headers(settings_client)
    resp = await settings_client.get("/api/settings/providers", headers=headers)
    assert resp.status == 200
    raw_text = await resp.text()
    assert "or-env-canary" not in raw_text
    payload = json.loads(raw_text)

    specs = {spec["id"]: spec for spec in payload["provider_specs"]}
    assert [spec["id"] for spec in payload["provider_specs"][:6]] == [
        "openai",
        "openrouter",
        "anthropic",
        "google",
        "ollama",
        "openai-compatible",
    ]
    assert specs["openai"] == {
        "id": "openai",
        "label": "OpenAI",
        "protocol": "openai",
        "default_endpoint": "https://api.openai.com",
        "allowed_auth": ["environment", "inline", "none"],
        "env_var": "OPENAI_API_KEY",
        "env_configured": False,
        "require_auth_on_default_endpoint": True,
        "restrict_env_auth_to_default_endpoint": True,
        "speech_capable": True,
    }
    assert specs["openrouter"] == {
        "id": "openrouter",
        "label": "OpenRouter",
        "protocol": "openai",
        "default_endpoint": "https://openrouter.ai/api/v1",
        "allowed_auth": ["environment", "inline"],
        "env_var": "OPENROUTER_API_KEY",
        "env_configured": True,
        "require_auth_on_default_endpoint": False,
        "restrict_env_auth_to_default_endpoint": False,
        "speech_capable": False,
    }
    assert specs["anthropic"]["label"] == "Anthropic"
    assert specs["anthropic"]["protocol"] == "anthropic"
    assert specs["anthropic"]["env_var"] == "ANTHROPIC_API_KEY"
    assert specs["anthropic"]["allowed_auth"] == ["environment", "inline"]
    assert specs["google"]["label"] == "Google Gemini"
    assert specs["google"]["protocol"] == "google"
    assert specs["google"]["env_var"] == "GOOGLE_API_KEY"
    assert specs["google"]["allowed_auth"] == ["environment", "inline"]
    assert specs["ollama"] == {
        "id": "ollama",
        "label": "Ollama",
        "protocol": "ollama",
        "default_endpoint": "http://localhost:11434",
        "allowed_auth": ["inline", "none"],
        "env_var": None,
        "env_configured": False,
        "require_auth_on_default_endpoint": False,
        "restrict_env_auth_to_default_endpoint": False,
        "speech_capable": False,
    }
    assert specs["openai-compatible"] == {
        "id": "openai-compatible",
        "label": "Custom OpenAI-Compatible",
        "protocol": "openai",
        "default_endpoint": "",
        "allowed_auth": ["inline", "none"],
        "env_var": None,
        "env_configured": False,
        "require_auth_on_default_endpoint": False,
        "restrict_env_auth_to_default_endpoint": False,
        "speech_capable": False,
    }

    # Ollama remains available as a built-in preset even when vauxr-support is disabled.
    from vauxr.plugins.host import get_default_host

    host = get_default_host()
    if "vauxr-support" in host.plugins:
        host.plugins["vauxr-support"].state = "disabled"
    resp_disabled = await settings_client.get("/api/settings/providers", headers=headers)
    assert resp_disabled.status == 200
    disabled_specs = {spec["id"]: spec for spec in (await resp_disabled.json())["provider_specs"]}
    assert "ollama" in disabled_specs
    assert disabled_specs["ollama"]["protocol"] == "ollama"


async def test_protocol_aware_model_discovery(settings_client):
    seen: list[tuple[str, dict[str, str], str]] = []

    async def openai_models(request):
        seen.append((request.path, dict(request.headers), request.query_string))
        assert request.headers.get("Authorization") == "Bearer oa-key"
        return web.json_response({"data": [{"id": "gpt-4o"}, {"id": "gpt-4o-mini"}]})

    async def openrouter_models(request):
        seen.append((request.path, dict(request.headers), request.query_string))
        assert request.headers.get("Authorization") == "Bearer or-key"
        return web.json_response({"data": [{"id": "openai/gpt-4o"}]})

    async def anthropic_models(request):
        seen.append((request.path, dict(request.headers), request.query_string))
        assert request.headers.get("x-api-key") == "ant-key"
        assert request.headers.get("anthropic-version") == "2023-06-01"
        return web.json_response({"data": [{"id": "claude-sonnet-4-5"}]})

    async def google_models(request):
        seen.append((request.path, dict(request.headers), request.query_string))
        assert request.query.get("key") == "gem-key"
        return web.json_response(
            {"models": [{"name": "models/gemini-2.5-flash"}, {"name": "gemini-2.5-pro"}]}
        )

    async def ollama_tags(request):
        seen.append((request.path, dict(request.headers), request.query_string))
        return web.json_response({"models": [{"name": "qwen2.5:7b"}]})

    app = web.Application()
    app.router.add_get("/v1/models", openai_models)
    app.router.add_get("/api/v1/models", openrouter_models)
    app.router.add_get("/anthropic/v1/models", anthropic_models)
    app.router.add_get("/v1beta/models", google_models)
    app.router.add_get("/api/tags", ollama_tags)

    async with TestServer(app) as upstream:
        base = str(upstream.make_url("")).rstrip("/")
        store = ProviderStore()
        store.save(
            "oa",
            profile(provider="openai", endpoint=base, auth="inline", credential="oa-key"),
        )
        store.save(
            "or",
            profile(provider="openrouter", endpoint=base + "/api/v1", auth="inline", credential="or-key"),
        )
        store.save(
            "ant",
            profile(provider="anthropic", endpoint=base + "/anthropic", auth="inline", credential="ant-key"),
        )
        store.save(
            "gem",
            profile(provider="google", endpoint=base, auth="inline", credential="gem-key"),
        )
        store.save(
            "oll",
            profile(provider="ollama", endpoint=base, auth="none"),
        )

        assert await discover_profile("oa") == {
            "models": ["gpt-4o", "gpt-4o-mini"],
            "discovered": [
                {"id": "gpt-4o", "kind": "llm", "voices": []},
                {"id": "gpt-4o-mini", "kind": "llm", "voices": []},
            ],
            "source": "openai-models",
        }
        assert await discover_profile("or") == {
            "models": ["openai/gpt-4o"],
            "discovered": [{"id": "openai/gpt-4o", "kind": "llm", "voices": []}],
            "source": "openai-models",
        }
        assert await discover_profile("ant") == {
            "models": ["claude-sonnet-4-5"],
            "discovered": [{"id": "claude-sonnet-4-5", "kind": "llm", "voices": []}],
            "source": "anthropic-models",
        }
        assert await discover_profile("gem") == {
            "models": ["gemini-2.5-flash", "gemini-2.5-pro"],
            "discovered": [
                {"id": "gemini-2.5-flash", "kind": "llm", "voices": []},
                {"id": "gemini-2.5-pro", "kind": "llm", "voices": []},
            ],
            "source": "google-models",
        }
        assert await discover_profile("oll") == {
            "models": ["qwen2.5:7b"],
            "discovered": [{"id": "qwen2.5:7b", "kind": "llm", "voices": []}],
            "source": "ollama-tags",
        }
        assert [entry[0] for entry in seen] == [
            "/v1/models",
            "/api/v1/models",
            "/anthropic/v1/models",
            "/v1beta/models",
            "/api/tags",
        ]
