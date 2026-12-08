# Persistent configuration

The following files in `DATA_DIR` are authoritative. Missing files initialize a
fresh configuration. Existing malformed files fail startup with a logged path,
field and correction, without including secret values. Manual edits take effect
on restart; management API edits apply to subsequent turns.
Native runs default `DATA_DIR` to `./data` relative to the working directory;
Compose sets it to `/data` inside the container.

| File | Owns |
| --- | --- |
| `config.json` | Server listeners, owner origin, TLS/ACME, Direct URL, WebRTC, speech bootstrap, telemetry override and pairing prompts |
| `settings-secrets.json` | Private credentials managed by provider profiles; never returned by the management API |
| `speech.json` | STT, TTS and realtime provider registry, global selections and per-device overrides |
| `agents.json` | Agent/integration routing metadata and the sole active-agent selection |
| `authz.json` | Scoped credential verifiers, owner authorization and enrollment/lifecycle proofs |
| `devices.json` | Device names, transport, follow-up, barge-in, output rate and button actions |

Webhooks retain their independent `webhooks.json` store. The private OpenClaw
Direct signing identity remains in `vauxr-identity.json`; it is not a routing
selection or a Vauxr client credential. TLS certificate/key and model-cache
files retain their separate documented deployment locations. Lock files hold no
configuration.

## Server settings and pairing

Put nonsecret settings in `data/config.json` (or `$DATA_DIR/config.json`).
A fresh install does not need this file: Vauxr writes initial pairing prompts
without saving environment values or credentials. To customize it, create the
file before starting, or edit it and restart. For example:

```json
{
  "owner": {"origin": "http://192.168.1.20:8080"},
  "realtime": {"enabled": true},
  "speech": {"stt_url": "tcp://127.0.0.1:10300", "tts_url": "tcp://127.0.0.1:10200"}
}
```

**Precedence:** An explicit JSON key wins, including `false`, `""` (where
accepted), and `[]`. If a key is absent, Vauxr uses the corresponding process
environment variable, then its built-in default. Existing JSON settings
already saved by a prior version continue to win. Legacy environment-only
installs need no conversion; to migrate, copy only nonsecret settings to JSON,
remove the corresponding environment values, and restart. Vauxr does not
source dotenv files. Compose can still use exported variables, a deployment
override, or its existing interpolation environment for compatibility.

| Section | Keys → legacy environment fallbacks |
| --- | --- |
| `server` | `ws_port` → `WS_PORT`; `http_port` → `HTTP_PORT`; `log_level` → `LOG_LEVEL`; `streaming_tts_idle_pause_ms` → `STREAMING_TTS_IDLE_PAUSE_MS`; `device_id_length` → `DEVICE_ID_LENGTH` |
| `owner` | `origin` → `OWNER_HTTPS_ORIGIN` or `OWNER_HTTP_ORIGIN`; `trusted_proxies` (array of CIDR strings) → comma-separated `OWNER_TRUSTED_PROXIES` |
| `tls` | `enabled` → `HTTPS_ENABLED`; `port` → `HTTPS_PORT`; `cert_file` → `HTTPS_CERT_FILE`; `key_file` → `HTTPS_KEY_FILE`; `acme_route53_enabled` → `ACME_ROUTE53_ENABLED`; `acme_domain` → `ACME_DOMAIN`; `acme_email` → `ACME_EMAIL`; `acme_staging` → `ACME_STAGING`; `acme_accept_tos` → `ACME_ACCEPT_TOS` |
| `openclaw` | `url` → `OPENCLAW_URL` |
| `realtime` | `enabled` → `REALTIME_ENABLED`; `esp32_mode` → `REALTIME_ESP32`; `host` → `REALTIME_HOST`; `stun_url` → `REALTIME_STUN_URL`; `offer_path` → `REALTIME_OFFER_PATH`; `output_gain_db` → `REALTIME_OUTPUT_GAIN_DB`; `audio_diagnostics` → `REALTIME_AUDIO_DIAGNOSTICS`; `record_dir` → `VAUXR_RECORD_DIR` |
| `speech` | `stt_url` → `STT_URL`, then `WHISPER_URL`; `tts_url` → `TTS_URL`, then `PIPER_URL`; `tts_voice` → `TTS_VOICE`, then `PIPER_VOICE` (first nonempty variable wins) |
| `telemetry` | `enabled: false` forces reporting off. `VAUXR_TELEMETRY_ENABLED=false` also forces it off regardless of JSON. Neither source can override an owner's saved opt-out to enable reporting. |
| `pairing` | `prompts.intro` (1–400 characters) and `prompts.code` (1–200 characters). The code prompt must contain `{code}` exactly once; the intro must not contain it. |

An unset JSON owner origin uses the legacy trust rules: presence of
`OWNER_HTTPS_ORIGIN` or a proxy list requires HTTPS, with no fallback to HTTP
on invalid configuration. An explicitly empty legacy proxy variable remains
invalid; use `trusted_proxies: []` to clear it. Proxy trust and native TLS are
mutually exclusive. Use distinct listener ports (1–65535); set the exact
browser origin separately, including any nondefault port. If changing a
container's internal listener ports, update its published port mappings too.

**Do not put secrets in `config.json` or Compose's interpolation file.**
Inject `OPENCLAW_TOKEN`, `OPERATOR_TOKEN`, `OPENAI_API_KEY` and AWS credentials
via the deployment environment or an appropriate secret manager. Inline provider
credentials saved in the owner portal go to `settings-secrets.json` (mode 0600);
the default GPT-Live adapter uses the environment key. In `tls`, `key_file`
is a path, not the private key itself. `DATA_DIR` stays an environment setting
because it locates the file. Secrets and TLS private keys should not be checked in.

The pairing management API updates `pairing.prompts` without replacing other
sections. Agent activation never writes this file.
Native installs enable WebRTC by default and select the local IPv4 address
matching the configured owner origin for ICE. With no owner origin setting,
`http://localhost:8080` selects loopback for a browser on the same machine.
An explicit `realtime.host` or `REALTIME_HOST` overrides ICE selection. It may
be needed behind a proxy whose origin does not resolve to a local interface.
The owner origin itself remains an explicit trusted security boundary for
remote browsers and physical devices.

## Speech providers and selections

`speech.json` accepts schema version 1 or 2 and has four required fields: `version`, `providers`, `defaults` and
`devices`. Each provider has a unique `id`, `kind` (`stt`, `tts`, `realtime`),
`adapter`, `model`, `host`, `port`, and `voices` for TTS/realtime. Credentials are
not provider fields; OpenAI credentials remain deployment secrets. The shipped
OpenAI Live adapter requires its official `api.openai.com:443` endpoint.

New installs include Whisper, Piper, Parakeet v3, Kokoro, OpenAI TTS and OpenAI
Live, even if a service or API key is unavailable. Whisper and Piper are the
initial defaults. Their initial endpoints and voice come from the `speech` section above
(or its environment fallbacks). Once `speech.json` exists, edit the provider
registry there or in the owner portal; bootstrap values do not overwrite it.
Configure the registry's model, endpoint and voice labels for the services you
actually run. Unavailable services never cause an automatic provider fallback.
The generic Wyoming adapter supports additional configured deployments.

Defaults contain `mode` (`standard` or `realtime`), `stt_backend`, `tts_backend`
and `voices` (TTS provider ID → voice). `realtime_backend` selects a realtime
registry ID, and `realtime_voice` must belong to that provider. The runtime obtains
the model from the selected registry entry. A realtime selection requires a
realtime provider; custom registries can omit realtime when all selections use
Standard mode.

Agent policies and device assignments also live in `speech.json`: `agents`
maps agent IDs to `enabled_modes`, `default_mode` and a partial `selection`;
`assignments` maps device IDs to agent IDs; `capabilities` records device modes.
An explicit assignment wins over the active global agent. Agent selection layers
on global defaults, then device overrides layer on that result (voice maps merge
by provider ID). A local LangChain agent without a policy uses Standard mode.
An empty enabled-mode list is chat-only; dormant device overrides cannot enable
voice. Effective modes are intersected with agent and device capabilities.

`devices` maps stable device IDs to partial overrides of those settings. Missing
fields inherit the assigned/active agent's settings, then global defaults. The speech management API accepts those selection
fields; a per-device `null` removes an override. The device API's `pipeline_mode`
and `voice_mode` controls also write the speech `mode` override, rather than
persisting another pipeline selection in `devices.json`. Transport stays in
`devices.json`. Provider selection and editing remain separate from readiness
checks and service/model provisioning.

## Agents and enrollment

```json
{
  "version": 1,
  "agents": [],
  "active_agent": ""
}
```

Agent records contain `id`, `name`, `type`, `createdAt`, and optional boolean
`builtin` and `integration` flags. OpenClaw Direct is a persisted builtin record
with ID/type `openclaw-direct`. An empty active ID means no agent is selected.
Activation replaces this single selection; retiring the selected integration
clears it without selecting another agent automatically.

Completed integration enrollment durably registers metadata in `agents.json`.
ACK retries are idempotent, including after a metadata-write failure. Immutable
request bindings stay with enrollment proofs in `authz.json`; they are not a
second routing registry. Credential validity still gates routing immediately,
including when a credential is revoked or a storage write fails.

## Device IDs

New IDs are `dev_` plus a prefix of the public-key SHA-256 fingerprint.
`DEVICE_ID_LENGTH` controls the suffix length and defaults to 16 hexadecimal
characters; an explicit `server.device_id_length` takes precedence. Values must
be integers from 1 to 64. Existing durable key bindings retain their exact ID,
regardless of its length or later changes to this setting. Prefix collisions
cannot claim another key's identity.

Firmware and the browser retain the entire server-assigned ID with the key and
credential. Clients treat it as an opaque identifier rather than deriving it
from the key. Firmware can still read deployed version-1 journals, preserving
their original full fingerprint IDs; new journal writes use version 2.

## Obsolete configuration

There is no migration or preservation of legacy configuration. Startup removes
`channels.json`, `speech-providers.json`, `speech-settings.json` and
`pairing-prompts.json` after validating the current configuration. Legacy
`agents.json` and `config.json` schemas, including `openclawDirectActive`, must
be explicitly reconfigured. Integration proofs containing a legacy active-agent
field also require explicit reconfiguration. Missing enrolled routing metadata
produces an error instead of silently reconstructing a registry from proofs.
