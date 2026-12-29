# Persistent configuration

Vauxr keeps server configuration and mutable state in separate directories.

| Environment variable | Native default | Docker image | Contents |
| --- | --- | --- | --- |
| `VAUXR_CONFIG_DIR` | `.` | `.` | Nonsecret `config.json`; can be provisioned read-only |
| `VAUXR_DATA_DIR` | `./data` | `/data` | Writable runtime state and credentials |

Relative paths are resolved from the process working directory. The old
`DATA_DIR` variable is ignored. See [manual migration](how-to.md#migrating-existing-installations)
if upgrading from a single-directory install.
Malformed settings stop startup with a diagnostic that omits secret
values. Restart after manual edits; management API changes apply to new turns.

| To configure… | Edit or manage… |
| --- | --- |
| Listeners, owner access, WebRTC, speech bootstrap, telemetry or initial pairing prompts | [`config.json`](#server-settings-and-pairing) |
| Speech providers, defaults and device overrides | [`speech.json`](#speech-providers-and-selections) |
| Agent routing and the active agent | [`agents.json`](#agents-and-enrollment) |
| Names, transport, follow-up, barge-in, output rate or buttons | `devices.json` |
| Pairing prompts saved in the owner portal | `pairing-overrides.json` (in the data directory; takes precedence over initial prompts) |
| Provider credentials saved in the owner portal | `settings-secrets.json` (private; not returned by the API) |
| Owner authorization, credential verifiers or enrollment proofs | `authz.json` (managed by Vauxr) |

Webhooks use `webhooks.json`. OpenClaw Direct's private signing identity lives
in `vauxr-identity.json`; it is neither a routing choice nor a client credential.
Certificates and model caches live separately. Lock files store no settings.

## Server settings and pairing

Put nonsecret settings in `config.json` (or `$VAUXR_CONFIG_DIR/config.json`).
Startup creates missing directories and seeds a missing file with built-in pairing
prompts only. It does not write environment overrides or credentials to the file
and never overwrites an existing file. Provision it before first boot or edit it
and restart. For example:

```json
{
  "owner": {"origin": "http://192.168.1.20:8080"},
  "realtime": {"enabled": true},
  "speech": {"stt_url": "tcp://127.0.0.1:10300", "tts_url": "tcp://127.0.0.1:10200"}
}
```

**Precedence:** explicit JSON key → environment fallback → built-in default.
An accepted `false`, `""`, or `[]` counts as explicit. Existing environment-only
installs still work; to migrate, move nonsecret values to JSON, remove the
corresponding environment variables, and restart. Vauxr does not load dotenv files.

### Listeners and owner access

| JSON key | Environment fallback | Default | What it controls |
| --- | --- | --- | --- |
| `server.http_port` | `HTTP_PORT` | `8080` | HTTP API and owner portal |
| `server.ws_port` | `WS_PORT` | `8765` | Device WebSocket listener |
| `server.log_level` | `LOG_LEVEL` | `info` | Logging verbosity |
| `server.streaming_tts_idle_pause_ms` | `STREAMING_TTS_IDLE_PAUSE_MS` | `1000` | Streaming TTS idle pause in milliseconds |
| `server.device_id_length` | `DEVICE_ID_LENGTH` | `16` | New [device ID](#device-ids) suffix length |
| `owner.origin` | `OWNER_HTTPS_ORIGIN` or `OWNER_HTTP_ORIGIN` | `http://localhost:8080` for local HTTP | Exact trusted browser origin, with any nondefault port |
| `owner.trusted_proxies` | `OWNER_TRUSTED_PROXIES` | `[]` | Trusted HTTPS proxy CIDRs; use a JSON array or a comma-separated environment value |
| `openclaw.url` | `OPENCLAW_URL` | Unset | OpenClaw Direct endpoint; no embedded credentials |

- Use distinct listener ports (1–65535). Update Docker port mappings if you change its internal ports.
- Log verbosity follows `--log-level` (CLI) > `LOG_LEVEL` (env) > `server.log_level` (`config.json`) > `info`. Pass `--log-level` to `vauxr up` to persist `LOG_LEVEL` into the background service, or filter output on the fly with `vauxr logs --level <level>`.
- Without `owner.origin`, a set `OWNER_HTTPS_ORIGIN` or a nonempty proxy list requires a valid HTTPS origin. Invalid HTTPS settings do not fall back to HTTP.
- To clear proxy trust, use `"trusted_proxies": []` in the `owner` object. An empty legacy proxy variable is invalid.

### Native TLS and ACME

Choose [native TLS or an HTTPS proxy](how-to.md#optional-https-and-proxy), not both.
Native TLS requires an HTTPS owner origin.

| JSON key | Environment fallback | Default | What it controls |
| --- | --- | --- | --- |
| `tls.enabled` | `HTTPS_ENABLED` | `false` | Native HTTPS listener |
| `tls.port` | `HTTPS_PORT` | `8443` when enabled | HTTPS listener port |
| `tls.cert_file` | `HTTPS_CERT_FILE` | Unset | Certificate path for manual TLS |
| `tls.key_file` | `HTTPS_KEY_FILE` | Unset | Private-key path, not the key |
| `tls.acme_route53_enabled` | `ACME_ROUTE53_ENABLED` | `false` | Route 53 certificate automation instead of manual files |
| `tls.acme_domain` | `ACME_DOMAIN` | Unset | DNS name matching the HTTPS owner hostname |
| `tls.acme_email` | `ACME_EMAIL` | Unset | Required ACME contact email |
| `tls.acme_staging` | `ACME_STAGING` | `false` | Use the staging CA instead of production |
| `tls.acme_accept_tos` | `ACME_ACCEPT_TOS` | `false` | Required acceptance for automation |

### WebRTC and speech bootstrap

| JSON key | Environment fallback | Default | What it controls |
| --- | --- | --- | --- |
| `realtime.enabled` | `REALTIME_ENABLED` | `true` | WebRTC |
| `realtime.esp32_mode` | `REALTIME_ESP32` | `true` | ESP32 compatibility mode |
| `realtime.host` | `REALTIME_HOST` | Auto | Override the host used for ICE |
| `realtime.stun_url` | `REALTIME_STUN_URL` | Unset | Optional STUN server |
| `realtime.offer_path` | `REALTIME_OFFER_PATH` | `/device/webrtc/offer` | WebRTC offer endpoint; the default also accepts legacy `/api/offer` temporarily. A non-default override is exclusive. |
| `realtime.output_gain_db` | `REALTIME_OUTPUT_GAIN_DB` | `6.0` | Server default output gain in dB |
| `realtime.audio_diagnostics` | `REALTIME_AUDIO_DIAGNOSTICS` | `false` | WebRTC audio diagnostics |
| `realtime.record_dir` | `VAUXR_RECORD_DIR` | Unset | Optional audio recording directory |
| `realtime.taper.t_idle1_ms` | None | `8000` | Warm-idle taper timer before pausing the open microphone (positive integer ms) |
| `realtime.taper.t_idle2_ms` | None | `180000` | Warm-quiet inactivity timer before tearing down WebRTC (positive integer ms) |
| `realtime.vad.confidence` | None | `0.6` | Idle Silero VAD confidence threshold `(0, 1]` |
| `realtime.vad.start_secs` | None | `0.4` | Idle Silero VAD speech-onset duration in seconds `(0, inf)` |
| `realtime.vad.stop_secs` | None | `2.0` | Idle Silero VAD end-of-speech silence duration in seconds for physical devices `(0, inf)` |
| `realtime.vad.browser_stop_secs` | None | `0.7` | Idle and default barge-in Silero VAD end-of-speech silence duration in seconds for browser devices `(0, inf)` |
| `realtime.vad.min_volume` | None | `0.1` | Idle Silero VAD minimum smoothed volume floor `[0, 1]` |
| `realtime.vad_barge_in.confidence` | None | `0.85` | Barge-in Silero VAD confidence threshold while the assistant is speaking `(0, 1]` |
| `realtime.vad_barge_in.start_secs` | None | `0.6` | Barge-in Silero VAD speech-onset duration in seconds `(0, inf)` |
| `realtime.vad_barge_in.stop_secs` | None | Inherits `vad.browser_stop_secs` (browser) or `vad.stop_secs` (physical) | Explicit barge-in end-of-speech silence duration in seconds `(0, inf)` |
| `realtime.vad_barge_in.min_volume` | None | `0.45` | Barge-in Silero VAD minimum smoothed volume floor `[0, 1]` |
| `speech.stt_url` | `STT_URL`, then `WHISPER_URL` | `tcp://127.0.0.1:10300` | Initial Whisper endpoint |
| `speech.tts_url` | `TTS_URL`, then `PIPER_URL` | `tcp://127.0.0.1:10200` | Initial Piper endpoint |
| `speech.tts_voice` | `TTS_VOICE`, then `PIPER_VOICE` | `en_US-libritts_r-medium` | Initial Piper voice |

For speech bootstrap, the first nonempty environment variable wins if the JSON
key is absent. Once `speech.json` exists, change providers there or in the owner
portal; bootstrap settings do not overwrite it.

For ICE, native runs use a local IPv4 address matching the owner origin
(loopback for the default localhost origin). Set `realtime.host` if the origin
does not resolve to a local interface, for example behind a proxy. This does not
change which origin Vauxr trusts.

### Telemetry, pairing and secrets

| JSON key | Environment control | Rule |
| --- | --- | --- |
| `telemetry.enabled` | `VAUXR_TELEMETRY_ENABLED=false` | Either source can [force reporting off](how-to.md#turn-off-usage-reporting). Neither can override an owner's opt-out. |
| `pairing.prompts.intro` | None | 1–400 characters; no `{code}` placeholder |
| `pairing.prompts.code` | None | 1–200 characters; exactly one `{code}` placeholder |

The pairing API saves edits in the writable data directory, not in
`config.json`. Activating an agent does not write `config.json`.

**Keep secrets out of `config.json`, examples and Git.** Inject
`OPENCLAW_TOKEN`, `OPERATOR_TOKEN`, `OPENAI_API_KEY` and AWS credentials through
the deployment environment or a secret manager. Provider credentials saved in
the portal go to `settings-secrets.json` (mode 0600); the default GPT-Live
adapter uses the environment key.

## Speech providers and selections

`speech.json` accepts schema version 1 or 2. Required fields are `version`,
`providers`, `defaults` and `devices`.

| Field | What it controls |
| --- | --- |
| `providers` | Registry entries with unique `id`, `kind` (`stt`, `tts`, `realtime`), `adapter`, `model`, `host`, `port`, and `voices` for TTS/realtime. No credentials. |
| `defaults` | `mode` (legacy `standard` for Pipeline or `realtime` for Live; canonical names are also accepted), `stt_backend`, `tts_backend`, and `voices` (TTS provider ID → voice). For realtime, `realtime_backend` selects the provider and model; `realtime_voice` must belong to it. |
| `agents` | Per-agent policy: `enabled_modes`, `default_mode`, and partial `selection`. |
| `assignments` / `capabilities` | Default agent assignments and device capabilities. |
| `available_agent_ids` | Ordered list of selected agent IDs per device. Older assignments still appear in the list. Only the default is used to route voice. |
| `devices` | Partial overrides by stable device ID. Send `null` through the API to remove an override. |

New installs list Whisper, Piper, Parakeet v3, Kokoro, OpenAI TTS and OpenAI
Live. Whisper and Piper are initially selected. Use the generic Wyoming adapter
for other Wyoming services; OpenAI Live requires `api.openai.com:443`. A
Pipeline-only registry can omit realtime. Selecting a provider does not start a
service or install models, and an unavailable service does not trigger fallback.

### Which settings does a device use?

![Voice settings flow from global defaults through agent policy to device overrides. Mode availability is checked separately.](diagrams/speech-selection.svg)

- A local LangChain agent without a policy uses Pipeline mode. An empty
  `enabled_modes` list makes an agent chat-only; device overrides cannot enable voice.
- The device API's `pipeline_mode` and `voice_mode` controls write the speech
  `mode` override. Transport remains in `devices.json`.

See [`SpeechStore`](../src/vauxr/speech/store.py) for selection and mode checks,
or [how to change speech safely](how-to.md#change-speech-without-losing-the-working-selection).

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

Obsolete file schemas are not migrated (legacy environment fallbacks still work). Startup removes
`channels.json`, `speech-providers.json`, `speech-settings.json` and
`pairing-prompts.json` after validating the current configuration. Legacy
`agents.json` and `config.json` schemas, including `openclawDirectActive`, must
be explicitly reconfigured. Integration proofs containing a legacy active-agent
field also require explicit reconfiguration. Missing enrolled routing metadata
produces an error instead of silently reconstructing a registry from proofs.
