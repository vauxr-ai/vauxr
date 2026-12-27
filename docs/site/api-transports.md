# Transport API reference

### Device WebSocket — `GET /device`

Hardware speakers and browser voice clients keep this connection open to
authenticate, discover voice policy, and report status and button gestures.
Pipeline voice turns can send microphone PCM and receive playback PCM over
this socket. Devices also receive remote commands such as `set_volume`,
`mute`, `unmute`, `reboot`, and `ota` here.

### Agent WebSocket — `GET /agent`

External AI backends and plugins authenticate with `agent.auth`, receive
user transcripts, stream replies, and send asynchronous voice follow-ups.
For Live and Fast Delegator with an enrolled OpenClaw target, `bootstrap` opens a conversation scope,
`record` saves conversation fragments, `consult` asks the agent to handle
a user turn, and `release` closes the scope without deleting the conversation.

### WebRTC signaling — `POST /device/webrtc/offer`

When WebRTC is enabled and `realtime.start` arms a wake that needs a new
peer, the device sends an SDP offer to the advertised URL and applies the
SDP answer. A warm wake can reuse its peer without another offer. WebRTC
carries Realtime audio over RTP; device control stays on `/device`. A
physical cold wake can send microphone PCM over the device WebSocket while
the peer comes up.

See the [HTTP API](api.md) for REST operations, [types and instances](concepts.md)
for identity and routing, and [Build a browser voice client](browser-client.md)
for the TypeScript workflow. The [transport coverage ledger](https://github.com/vauxr-ai/vauxr/blob/develop/docs/site/api-transport-coverage.json)
maps the routes and operations to implementation evidence.

## Routes and authority

| Method/path | Status | Contract |
| --- | --- | --- |
| GET `/device` | Shipping device transport | WebSocket upgrade, then device credential in JSON control frames |
| GET `/ws` | Temporary migration alias | Same handler and authentication as `/device`; use `/device` for new clients |
| GET `/agent` | Shipping integration transport | WebSocket upgrade, then `agent.auth` within 10 seconds |
| POST `/device/webrtc/offer` | Conditional WebRTC signaling | Device credential, active realtime wake, JSON SDP offer |
| POST `/api/offer` | Temporary default-path alias | Same handler and authentication as `/device/webrtc/offer` |

`/agent` is `cfg.agent.ws_path` (currently fixed by config construction).
`/device/webrtc/offer` is `cfg.realtime.offer_path`, configurable with
`REALTIME_OFFER_PATH` or persisted realtime configuration. The default also registers
`/api/offer` temporarily for existing clients, with the same authorization and middleware.
An explicit non-default path is exclusive; it does not add either default route. Only
`realtime.enabled` registers it; optional realtime dependencies must be installed.
Advertising/arming the device WebRTC path additionally requires a usable
ICE host (explicit `REALTIME_HOST` or a local IPv4 address matching the trusted
owner origin) and compatible device policy. Disabled registration does **not**
produce a promised JSON API error: the static catch-all may handle that path.
Each GET registration also gets aiohttp's implicit HEAD route; HEAD is not a
second supported wire protocol. Both HTTP and WS listeners serve the same app
(default ports 8080 and 8765); enabled TLS adds a listener, not separate routes.

No query parameter authenticates a transport. Owner cookies do not substitute
for enrolled device or integration credentials. Credentials remain live-checked;
rotation/revocation can close sockets and stop retained media. Legacy shared
`DEVICE_TOKEN` is not authority. Use WSS/HTTPS at the configured authority when
TLS is configured. Owner-cookie middleware additionally checks exact origin,
authority and mutation CSRF when such cookies accompany a request.

The agent upgrade rejects any query string, duplicate Origin, an Origin other
than the configured owner origin, and insecure requests when that origin is
HTTPS (HTTP 403 before upgrade). A non-browser agent may omit Origin. Device
upgrade itself does not authenticate: successful 101 is not admission to audio.

## Device WebSocket: `/device`

An authenticated device whose credential is revoked is closed with WebSocket code `4003` (authorization revoked). Treat this as terminal; do not reconnect with that credential. Authorization failures may also arrive as `UNAUTHORIZED` or `FORBIDDEN` error frames before close. Ordinary network closes do not indicate revocation.

`/ws` remains a temporary migration alias with identical authentication and behavior.

Text frames are JSON objects with string `type`. Unknown extra keys generally
are ignored, not a versioned schema negotiation. Malformed/non-object JSON or
non-string type returns `{"type":"error","code":"INVALID_MESSAGE","message":"Invalid JSON"}`.

First send `hello`, `voice.start` or `realtime.start` with `token` (string enrolled
device credential) and `device_id` (string matching its subject). `hello` is the
normal handshake. The principal and device identity bind to the connection;
subsequent messages may omit token/device_id. If supplied they must resolve to
the same live principal and identity, except that `device.status` ignores any
payload `device_id` and uses the socket identity. A replacement connection
takes over output for that device. Permission failure sends error code
`UNAUTHORIZED` (no current credential) or `FORBIDDEN` (wrong operation/identity),
message `Access denied`, and closes the socket. Unknown string operations are
rejected by this authorization gate, not a reliable `UNKNOWN_MESSAGE` response.

### Client → server controls

All rows require the bound device identity. Fields below are in addition to `type`.

| Type | Fields, defaults and effect |
| --- | --- |
| `hello` | First-frame credential/identity as above; optional `caps: string[]` (non-strings ignored, default empty), `platform: string`, `fw_version: string`, output-rate hints below, and optional `volume`. Registers an idle device and returns server policy. The exact `realtime.followup` capability applies only to this authenticated connection. |
| `voice.start` | Optional `name` (registration metadata), output-rate hints. Aborts old Pipeline turn, clears capture, resolves speech settings, enters listening and returns `ready`. Ignored during active realtime. |
| `voice.end` | No fields. Ends Pipeline capture and starts asynchronous processing; without listening returns `INVALID_STATE` / `Not in listening state`. Ignored during realtime. |
| `abort` | No fields. Clears Pipeline capture/active output or stops realtime; no success acknowledgement. |
| `realtime.start` | Optional `name`, rate hints; physical cold wake requires `startup_id: integer` in 1…4294967295. Browser `mode: "pipeline"` (legacy `"standard"` also accepted) starts Pipeline on WebRTC without WebSocket pre-roll; it requires durable browser enrollment, Pipeline voice policy, and a startup ID. Browser `mode: "live"` starts Live subject to voice policy. Native starts without an explicit browser mode use the selected pipeline. Returns `ready` (native) or `realtime.armed` (browser). Native cold follow-up also supplies `followup_request_id: string`. |
| `realtime.media_ready` | `startup_id: integer`, `next_seq: integer`; closes the WS pre-roll segment only when startup ID matches and next sequence is exact. Invalid types/stale IDs do not complete startup. |
| `realtime.followup.ready` | `request_id: string`; signals media readiness for the matching native wake on this socket, after arming on the cold path. Not a playback receipt. |
| `realtime.followup.rejected` | `request_id: string`, optional `reason: string`; fails the matching wake before ready. Unknown reasons are logged as `unknown`. |
| `realtime.pause` | Pause realtime microphone admission (warm quiet), no acknowledgement. |
| `realtime.resume` | Resume realtime microphone admission, no acknowledgement. |
| `realtime.stop` | Optional `reason: string` for [stop diagnostics](#realtime-stop-diagnostics). Stops peer/startup and aborts the local turn regardless of reason; no acknowledgement. |
| `device.status` | After an authenticated `hello`, report speaker volume for this connection; no acknowledgement. |
| `device.button` | Optional `button: string` (default `action`), `gesture: string` (default empty). Schedules configured button action using authenticated device identity; not an arbitrary webhook target. |
| `text.input` | `request_id: string` (32 lowercase hex characters), `text: string` (1–2000 characters after trimming). Sends a bounded typed turn to the device's selected agent without starting voice/media; returns `chat.reply` or a request-scoped `error` (`INVALID_MESSAGE` or `CHAT_ERROR`) with the matching `request_id`. |

Permissions map respectively to `device.connect`, `device.audio`,
`device.self_control` and `device.button` in `auth/policy.py`. Owner and
integration credentials cannot impersonate a device here.

Rate hints: positive numeric `output_sample_rate`, falling back to `sample_rate`,
are converted to integer Hz; then persisted output rate, then platform defaults
apply. These are playback hints, **not** microphone-format negotiation.

Include `"volume": 40` in `hello` to report the current speaker level on
connect. After that authenticated `hello`, report changes on the same socket:

```json
{"type":"device.status","volume":65}
```

Both frames accept JSON integers from 0 through 100 inclusive, not booleans,
strings, or decimals. Missing or invalid values leave the last valid report
unchanged. A status frame cannot target another device, and a superseded socket
cannot update the replacement's report.

[GET `/api/devices`](api-http-control.md#get-apidevices) returns the last reported
`volume` for each connected device, or `null` if it hasn't reported one.
Sending a `set_volume` command does not change this field by itself. The report
survives voice starts on the same socket, but is not saved across disconnects
or carried over to a replacement socket. Report it again in the new `hello`.

### Realtime stop diagnostics

An authenticated device can send `{"type":"realtime.stop","reason":"warm_taper_expired"}`
when its warm peer times out. The server logs `realtime.stop reason=warm_taper_expired`
at INFO. If the field is omitted, no reason is logged; an unrecognized value
(including a non-string or `null`) is logged as `unknown`, never as raw device input.
Internal cleanup supplies no device reason.

The allowlist is:

- Lifecycle: `normal_stop`, `warm_taper_expired`, `peer_dropped`, `already_open`.
- Startup and capture: `start_send_failed`, `capture_alloc_failed`, `ready_timeout`,
  `ready_audio_end`, `capture_failed`, `webrtc_not_inited`, `loop_alloc_failed`,
  `http_alloc_failed`.
- Peer and media: `peer_open_failed`, `peer_new_conn_failed`, `peer_connect_failed`,
  `peer_connect_timeout`, `media_start_failed`, `media_ready_send_failed`.

### Server → device controls and audio

| Type | Payload |
| --- | --- |
| `hello` | `pipeline_mode` (selected mode or null for chat-only), `chat_only: boolean`, `voice_enabled: boolean`, `realtime: object` below |
| `ready` | No additional fields; capture/start accepted, not completed audio |
| `realtime.armed` | Browser armed; send SDP offer next. Browser Pipeline echoes its `startup_id` |
| `realtime.ready` | Realtime pipeline ready; not a playback receipt |
| `realtime.followup` | `request_id: string` (32 hex characters), `path: "cold" \| "warm"`, `expect_user: false`; prepares media for a native reply, without asking for user speech. |
| `realtime.followup.cancel` | `request_id: string`; best-effort cleanup of an abandoned wake before audible output, not another delivery attempt. |
| `speech.start` | Realtime detected speech |
| `transcript` | `text: string`, recognized user utterance |
| `transcript.reply` | `text: string`, completed Pipeline agent reply for browser devices |
| `chat.reply` | `request_id: string`, `text: string`, completed agent reply for a `text.input` request |
| `audio.start` | Pipeline PCM output includes `sample_rate: integer` Hz; realtime control may omit it because media is on RTP |
| `audio.end` | `follow_up: boolean`; server's next-listen policy, not proof the listener heard all output |
| `device.control` | `command: string`, optional `params`; see below |
| `error` | `code: string`, `message: string`, optional `request_id: string` (echoed for request-scoped `text.input` errors) |

Disabled hello realtime policy is `{"enabled":false,"transport":"ws"}`.
Enabled policy has `enabled:true`, `transport:"webrtc"`, absolute same-origin
`offer_url`, `stun` URL, `startup:"ws_pcm_v1"`, and
`voice_source` (`live_voice_settings` or `speech_settings`), plus device policy
extras from `devices/settings.py`: `taper.t_idle1_ms: integer` (8000),
`taper.t_idle2_ms: integer` (180000), `vad.confidence: number` (0.6),
`vad.start_secs: number` (0.4), `vad.stop_secs: number` (2.0), and
`vad.min_volume: number` (0.1). Follow this policy rather than constructing
an offer URL from the ICE host. `VOICE_CONFLICT` can follow hello.

Binary frame format is **one type byte + two sequence bytes (unsigned big-endian)
+ raw PCM payload**. Input type `0x01` is signed 16-bit little-endian, 16 kHz mono
microphone PCM. Output `0x02` is TTS; `0x03` is proactive announcement PCM at the
advertised output sample rate. Sequence is 16-bit and wraps. Frames shorter than
three bytes or non-`0x01` device binary types are silently discarded; binary
before valid registration/current socket ownership closes the connection.
Pipeline capture buffers payloads only while listening, does not enforce input
sequence continuity and does not expose a transport-level backpressure protocol.
Do not describe the bounded realtime startup queue as a bound on Pipeline capture.

Physical cold realtime startup sends ordered WS PCM starting at sequence zero
while constructing WebRTC. POST the offer with the same startup ID. Only after
the RTP sender is usable send `realtime.media_ready` with the next unsent WS
sequence, then stop WS pre-roll. The server drains that finite segment before
queued RTP, preserving order; setup has a 20-second timeout and a 15-second audio
budget, with paced replay at 1.15× and at most four seconds of burst credit.
Empty/odd-length PCM or discontinuous sequence fails startup. Warm re-wake on an
existing live peer can return `ready` without a new pre-roll segment. Stop,
disconnect or credential retirement tears down the associated startup/peer;
replacement wakes are identity-fenced from old cleanup. There is no replay or
resume cursor across reconnects: reconnect, authenticate and obtain policy again.

Other device errors include `VOICE_CONFLICT`, `SPEECH_UNAVAILABLE`,
`REALTIME_UNAVAILABLE`, `REALTIME_STARTUP_REQUIRED`, `REALTIME_STARTUP_SEQUENCE`,
`REALTIME_STARTUP_TIMEOUT`, `REALTIME_STARTUP_OVERFLOW`, `REALTIME_STARTUP_FAILED`,
`PIPELINE_ERROR`, `STT_ERROR`, `TTS_ERROR`, `NO_AGENT`, and `BACKEND_ERROR`.
Not every error closes the socket. Abort/cancel suppresses retired local output;
it is not an assertion that an external agent's action was cancelled.

`device.control` commands emitted by HTTP command handling are `set_volume`,
`mute`, `unmute`, `reboot`, `ota`; optional `params` is forwarded. OTA requires
`params.url` with HTTP/HTTPS URL. `set_barge_in` instead updates persisted
`barge_in` from boolean `params.enabled`, with no corresponding command frame.
Button actions can also emit configured control frames. See HTTP reference for
administrative request authority; a queued command is not a device execution receipt.

### Minimal Pipeline capture example

Replace placeholders locally; do not paste credentials into shared logs. These
are source-checked frame examples, not executed live-device instructions.

```json
{"type":"hello","device_id":"DEVICE_ID","token":"DEVICE_CREDENTIAL","caps":[],"platform":"browser","output_sample_rate":24000}
```

After hello policy, send `{"type":"voice.start"}`, await `{"type":"ready"}`,
send binary frames such as header bytes `01 00 00` followed by valid PCM, then
`{"type":"voice.end"}`. Read transcript, output audio and `audio.end`. Send
`{"type":"abort"}` to stop local capture/output. There is no client-supplied
Pipeline device turn ID in this wire contract.

## Integration WebSocket: `/agent`

Send `{"type":"agent.auth","token":"INTEGRATION_CREDENTIAL"}` within 10 seconds.
The credential must permit `agent.connect` and identify an existing agent.
Success is `{"type":"agent.ready","agentId":"AGENT_ID","name":"Agent name"}`.
Replacement authentication closes the previous connection for that agent.
Pre-auth non-auth messages return `UNAUTHORIZED`; timeout sends `AUTH_TIMEOUT`
and closes. Bad credential gives `UNAUTHORIZED`, wrong role/subject gives
`FORBIDDEN`, both with `Access denied` and close. Binary frames are ignored;
text exceeding 65536 characters closes. Invalid JSON (including duplicate keys)
returns `INVALID_MESSAGE`; JSON non-objects are ignored.

### Pipeline transcript exchange

Server sends:

```json
{"type":"agent.transcript","deviceId":"DEVICE_ID","sessionKey":"vauxr:DEVICE_ID","text":"What time is it?"}
```

Optional `deviceDisplayName: string` is validated stored display metadata, never
identity or a routing key. Vauxr forwards the transcript text without browser
page context. The plugin responds with:

```json
{"type":"agent.response.delta","deviceId":"DEVICE_ID","runId":"RUN_ID","text":"It is noon."}
{"type":"agent.response.end","deviceId":"DEVICE_ID","runId":"RUN_ID"}
```

Or `agent.response.error` with the same string identifiers and `message` (default
`Agent error` if missing). Delta text must be string. The peer assigns `runId`;
the server binds its first response to an admitted transcript and retains a
bounded 256-origin history. Later frames correlate by connection, device and run.
Selected route, originating listener and text admission checks additionally fence
output. Missing IDs/text can be ignored; uncorrelated output after route change
returns `FORBIDDEN` without closing the shared integration. Recognized stale
output is discarded without cancelling unrelated devices or backend work.
Unknown authenticated operations instead fail authorization and close.

### Asynchronous voice follow-up

Send `{"type":"agent.followup","deviceId":"DEVICE_ID","idempotencyKey":"RESULT_ID","text":"The report is ready."}`
on the current authenticated `/agent` socket with `voice.respond`. The agent
must be selected for the exact connected, enrolled device; no previous voice
turn or run ID is required. Only these fields are accepted. `deviceId` is
1–256 characters, `idempotencyKey` is 1–128, and `text` is at most 2,000 and
must not be blank after removing any `[[follow_up]]` marker. Add that marker
to opt in to listening after playback; it is not spoken. Bare text plays
without reopening the microphone. Requests without string correlation fields
are ignored.
Keys are reserved on the current device connection, not across reconnects.

`agent.followup.result` echoes `deviceId` and `idempotencyKey` with `status`
and optional `reason`. `held` is interim: a busy device has up to 30 seconds
to become idle. Terminal status is `played`, `duplicate`, `offline`,
`rejected`, `expired` or `cancelled`. Route or socket loss cancels pending
delivery; a new prompt cancels a hold that was in a listening window.
There is no alternate speaker or replay across reconnects.

- **Pipeline and Realtime without the exact capability:** WebSocket
  `audio.start`, `0x03` PCM, then `audio.end` with `follow_up` set according
  to the marker on success. The server caps the estimated buffered PCM as it streams, replenishes
  that buffer after stalls, and waits for an estimated drain before sending
  `audio.end`, which can resume a warm WebRTC mic. Firmware does not acknowledge
  speaker drain and may hold short clips or rebuffered tails until `audio.end`.
  `played` reports server-side completion, not confirmed audible playback.
- **Realtime with `realtime.followup` in authenticated `hello.caps`:** the
  server sends a native wake on `/device`. Cold devices send `realtime.start`
  with the matching `followup_request_id` and a new `startup_id`, then
  negotiate `/device/webrtc/offer` with that startup ID and signal readiness. This is
  not a user-prompt startup: skip WS microphone pre-roll and
  `realtime.media_ready`. Warm devices reuse the live peer and signal
  readiness without a new start or offer. The server waits up to 15 seconds
  for the matching device, peer and provider to be ready. Success requires
  native WebRTC output to drain before `audio.end`. Listening resumes only
  when requested; `played` is still server-side evidence. Native rejection, timeout or
  failure never retries via WebSocket PCM.

### Realtime backend exchange (internal integration contract)

Server sends `agent.realtime.request` with string `requestId` (32 hex characters),
`deviceId`, `session` (ephemeral scope), `operation`, and object `payload` (default
`{}`); optional stored `deviceDisplayName`. Plugin answers
`agent.realtime.result` with the same `requestId` and `deviceId`, and either
`result: object` or truthy `error` (normally string). Missing string requestId
returns `INVALID_MESSAGE`. Only the matching connection, device and pending
request can complete the future, and the route must still be authorized. Default request timeout is 30 seconds; consult uses
300 seconds. Local timeout/cancellation removes the pending future, **does not**
send backend cancellation. Check backend status before retrying an action.

| Operation | Payload | Result from current plugin |
| --- | --- | --- |
| `bootstrap` | `{}` | `instructions: string`, `messages: {role,content}[]`, `sessionId: string`; opens ephemeral scope on durable device conversation |
| `record` | `fragments: array` (max 64) | `recorded: integer`; records without dispatching actions |
| `consult` | `request: string` (max 32000 characters at plugin) | `text: string`, optional `yielded: boolean`; dispatches verbatim speech from the latest complete, unrecorded user turn and may execute tools |
| `release` | `{}` | `released:true`; drops ephemeral scope, not durable transcript |

A consult that returns `yielded: true` with no text is not a completion report.
Live can speak a brief background-work acknowledgment. Fast Delegator already
acknowledges dispatch through Pipeline and does not speak a second reply for an
empty result. Later `agent.followup` delivery, if requested, is a separate operation.

Each record fragment has `id` matching `[a-zA-Z0-9_-]{1,100}`, `role` user or
assistant, `text: string` up to 16000 characters and optional `delivered: boolean`.
Undelivered assistant output is marked delivery-unconfirmed; record identity is
session + fragment ID. Non-bootstrap/release operations require a current scope.
A turn sent through `consult` is omitted from `record`: the backend dispatch
owns its user history entry even if its acknowledgement is lost. If no new
complete turn is available, there is no consult request. Casual user turns
and spoken assistant fragments continue through `record`.

Fast Delegator uses the selected device's configured, enrolled OpenClaw target
without selecting that target as the device's voice agent. The connector uses
the same durable, per-device conversation as Live. Direct exchanges use
`record` without dispatching a backend run. Before a delegated run, earlier
records must have committed; `consult` receives the original utterance once,
not a second copy or the fast model's summary. The Delegator's acknowledgment
is a separate assistant record. Its spoken timing is independent of its
position relative to the backend reply in OpenClaw chat. `release` removes the
temporary scope, not the conversation.

Plugin deduplicates realtime request work by request identity and serializes
non-consult work per device; this is not an HTTP idempotency guarantee.

### Physical Live listening controls

The selected, authenticated integration can send `agent.ui.action` for a
physical Live session. The legacy frame name does not grant browser control.
Send exactly `type`, `deviceId`, `requestId` (1–64 characters) and `action`:
`{"op":"voice_end"}` to end listening, or
`{"op":"voice_follow_up","seconds":4}` for a follow-up window of 1–8 whole seconds.

`agent.ui.result` echoes the request and device IDs. A successful reply
(`result.requested: true`) acknowledges the request, not a completed transition:
speech and outstanding backend work drain first. Unsupported operations,
inactive devices, and muted sessions return an error.

### Agent display name update (internal integration contract)

An authenticated peer permitted `voice.respond` can update a registered agent
display name without a voice turn. This does not control the browser.

| Type | Exact fields besides type | Reply |
| --- | --- | --- |
| `agent.ui.name.update` | `deviceId: string` (1–128 chars), `requestId: string` (1–64), `resourceId: string`, `newValue` (validated by agent rename) | `agent.ui.result` echoing requestId/deviceId, with `result:{resource_id,name}` or `error:"Name update unavailable"` |

The current plugin reconnects with exponential delay starting at one second,
capped at 30 seconds, and authenticates each new socket. This is consumer
behavior, not server-guaranteed delivery/replay. No network `agent.cancel`
operation is registered. The plugin type union includes `agent.device_state`,
but the inspected server does not emit it; do not depend on it.

## WebRTC signaling: POST `/device/webrtc/offer`

For a wake that needs a new peer, send JSON after a successful
`realtime.start` (including a native cold follow-up arm). Authentication
accepts an exact `Authorization: Bearer DEVICE_CREDENTIAL` or a body `token: string`. If both are
present they must authenticate to the same principal. Device identity must match
the credential's subject (`realtime.offer` permission); owner/integration tokens
are insufficient. Body keys:

| Key | Type / requirement |
| --- | --- |
| `sdp` | Required string SDP offer generated by the actual local peer; wrapper checks presence, underlying WebRTC library validates SDP |
| `type` | Required SDP type; use string `offer`; wrapper checks presence |
| `device_id` | Required enrolled device subject string |
| `token` | Optional only when valid Authorization header is supplied |
| `startup_id` | Integer matching armed physical cold wake or browser Pipeline wake; not required for a regular browser Live start |
| `pc_id` | Must be absent/null: caller-selected peer handles forbidden |
| `restart_pc` | Must be absent/false: peer restart selection forbidden |

Illustrative request shape (SDP placeholder is deliberately **not** valid SDP):

```json
{"sdp":"<SDP_GENERATED_BY_LOCAL_PEER>","type":"offer","device_id":"DEVICE_ID","token":"DEVICE_CREDENTIAL","startup_id":1}
```

The realtime WebRTC media pipeline uses [Pipecat](https://docs.pipecat.ai/) and
[SmallWebRTC](https://docs.pipecat.ai/server/services/transport/small-webrtc).

Success `200` passes through the SmallWebRTC answer object: `sdp: string`,
`type:"answer"`, `pc_id: string`. Treat the handle as opaque; it does not grant
re-offer authority. No public trickle-ICE, peer PATCH, DELETE or cancellation HTTP
endpoint is registered here. Media then uses negotiated WebRTC RTP/DTLS-SRTP;
device control stays on `/device`, not SSE. A successful answer alone is not proof
that ICE, authentication-dependent pipeline startup or audible playback completed.

For enrolled physical devices, the gateway limits DTLS to 1.2 so the initial
handshake fits in a single datagram for esp_peer firmware. Browser peers keep
the WebRTC stack's default DTLS version negotiation.

| Status | JSON `{error: string}` conditions |
| --- | --- |
| 400 | `Invalid JSON`, `Missing sdp/type` |
| 401 | `unauthorized` (credential invalid, integration dependency missing or credential retired during admission) |
| 403 | `forbidden` (wrong device/role, conflicting tokens, peer selection/restart), or `No active realtime session` |
| 409 | Chat-only/voice configuration conflict string; `Realtime wake superseded or already connected` |
| 500 | `realtime offer failed`, `No SDP answer` |
| 503 | `transport_teardown_unavailable` |

Malformed SDP is not guaranteed a 400: failures inside offer construction are
caught as 500 and abort that wake. Repeated/concurrent offers are fenced by wake
identity; a stale offer cannot terminate its replacement. Revocation retains
teardown authority until media cleanup completes.

## Streaming classification and limits

There is **no registered SSE endpoint or HTTP streaming-audio endpoint**.
`StreamResponse` type annotations alone do not imply SSE.
Firmware artifact download is a binary file stream, not an audio protocol (REST
reference owns it). Wyoming TCP audio is a server/provider dependency, not a
registered client-facing API route.
This page documents shipping routes plus the explicitly conditional signaling
route, not a redesigned transport or generic plugin tool catalogue.
