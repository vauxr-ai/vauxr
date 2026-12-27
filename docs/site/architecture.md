# Vauxr architecture

Vauxr is a Python 3.12 asyncio/aiohttp voice gateway. One application serves
HTTP management, device WebSockets and integration WebSockets. The optional realtime
WebRTC media pipeline uses [Pipecat](https://docs.pipecat.ai/) and
[SmallWebRTC](https://docs.pipecat.ai/server/services/transport/small-webrtc).
Wyoming speech services and LLM backends are external dependencies, not part of the gateway process. Local speech/backends
can operate without cloud APIs; selecting a hosted provider requires its service.

## Runtime boundaries

```mermaid
flowchart LR
    D[Device or browser] -->|/device WebSocket control and PCM| S[vauxr.server]
    D -->|/device/webrtc/offer SDP signaling when needed| R[vauxr.realtime]
    D <-->|WebRTC RTP audio| R
    W[React owner portal] -->|same-origin /api| H[vauxr.web]
    S --> P[vauxr.pipeline]
    P --> A[vauxr.agents]
    R --> A
    P --> V[vauxr.speech]
    R --> V
    O[OpenClaw plugin] <-->|/agent| A
```

`server.make_app()` installs transport, owner-session and operation-policy
middleware before registering routes. `run_server()` binds the **same app** on
8765 (conventionally WS) and 8080 (conventionally HTTP); these are not separate
security domains. Optional TLS adds another listener. Startup validates stored
configuration, credentials, speech and routing before serving traffic.

| Owner | Responsibility / source |
|---|---|
| `src/vauxr/server.py` | Device admission, connection identity, capture and realtime startup |
| `src/vauxr/web/` | Management APIs, owner cookies/CSRF, speech preview, webhooks, static UI |
| `src/vauxr/auth/` | Credential verification/current generation, operation policy, retained connection teardown |
| `src/vauxr/provisioning/` | Signed enrollment, integration pairing, durable credential lifecycle |
| `src/vauxr/agents/` | Routing metadata, inbound plugin transport, outbound direct OpenClaw, local adapters |
| `src/vauxr/pipeline.py` | Pipeline STT → agent/direct reply → segmented TTS and follow-up |
| `src/vauxr/announcements.py` | Shared HTTP and action-button announcement queue and playback |
| `src/vauxr/realtime/` | Pipecat sessions, startup input ownership, output consumption, teardown and diagnostics |
| `src/vauxr/speech/` | Server-owned deployments, immutable selections, Wyoming/OpenAI adapters |
| `src/vauxr/devices/` | Device config, connected registry, metrics, firmware delivery |
| `src/vauxr/settings/`, `src/vauxr/plugins/` | Provider secrets/settings and bundled integration distribution |
| `packages/sdk/` | JavaScript/TypeScript platform SDK (browser device transport and media adapters); see the [browser client guide](browser-client.md) |
| `web-client/src/` | React management portal and separately enrolled browser voice identity |

## Authority and persistence

`VAUXR_DATA_DIR` defaults to `./data` for native runs; the Docker image uses `/data`.
It must be writable. `VAUXR_CONFIG_DIR` defaults to `./config` (Docker:
`/config`); its `config.json` may be read-only. The file owns nonsecret server settings, including
listener and owner trust configuration; environment variables supply absent values. `agents.json` owns routing
metadata, while `authz.json` owns credential/enrollment authority. `speech.json`
owns speech providers and inherited selections. Device settings and provider
secrets have their own stores; do not treat routing metadata as credentials or
copy tokens into configuration examples.

Owner access is an exact configured HTTP/HTTPS origin plus a console-bootstrapped
owner session, not a shared device token. Cookie-authenticated mutations require
Origin and CSRF checks. Devices and integrations have separate scoped bearer
credentials. Device operations bind to the authenticated device ID; display names
are metadata, never routing identities. Current credential generation and live
socket ownership are rechecked during use. Use [`auth/policy.py`](https://github.com/vauxr-ai/vauxr/blob/develop/src/vauxr/auth/policy.py),
[`web/owner.py`](https://github.com/vauxr-ai/vauxr/blob/develop/src/vauxr/web/owner.py) and
[`provisioning/`](https://github.com/vauxr-ai/vauxr/tree/develop/src/vauxr/provisioning) for implementation details. The [quick start](start.md) covers owner setup; [configuration](https://github.com/vauxr-ai/vauxr/blob/develop/docs/configuration.md) owns persistence rules.

Browser voice persists its non-exportable Ed25519 private key and scoped device
credential in IndexedDB. Durable save/readback precedes credential ACK. Management
requests use the owner session through `web-client/src/auth/api.ts`; the browser
voice socket uses the separately enrolled device identity. Cross-origin Vite
serving is not an authenticated owner deployment.

## Device wire boundary

`protocol.py` parses JSON objects from **text** frames and audio from **binary**
frames. The first-byte JSON heuristic is a utility, not the server dispatcher.
Audio has a three-byte header: one type byte, two big-endian sequence bytes,
then PCM. Types are `0x01` microphone, `0x02` reply, `0x03` proactive push.
Pipeline microphone PCM is 16 kHz mono signed 16-bit; output rate is signalled
and negotiated, not inferred from the type byte. `audio.end.follow_up` controls
continued listening; it does not itself close a warm WebRTC session.

The browser Voice Assistant offers Pipeline mode over WebSocket PCM
or full-duplex WebRTC. The browser-only `realtime.start` with `mode: "standard"`
arms a peer tied to the authenticated socket and startup ID, without opening a
WebSocket pre-roll buffer. Once the tracks and speech pipeline are ready,
native microphone RTP flows through Silero, STT, the selected agent, and TTS.
Live uses the same control socket but a different media pipeline.

Initial device messages carry scoped credentials (`hello`, `voice.start` or
`realtime.start`). Later controls inherit the connection principal; supplying a
different identity/credential does not transfer ownership. See `WS_OPERATIONS`
in `auth/policy.py` for the allowlist and `server._authorize_message()` for checks.

### Realtime cold-to-warm handoff

The current physical-device startup is **ordered PCM streaming**, not the old
`voice.end.webrtc_connected` batch-transcription/text-seed protocol:

1. Device sends `realtime.start` with a nonzero 32-bit `startup_id`, then ordered
   WS microphone frames while signaling `/device/webrtc/offer` with the same startup ID.
2. Device stops the WS capture writer before starting WebRTC media. It sends
   `realtime.media_ready` with `startup_id` and `next_seq` (the next 16-bit WS sequence).
3. `StartupAudio.finish_ws()` checks identity and sequence. WS input is drained
   before queued RTP, only after a consumer is bound and provider input is ready.
   Replayed audio is paced; overflow, sequence mismatch and timeouts fail startup.
4. Live RTP takes over after the FIFO drains. Warm re-wakes reuse the peer; pause,
   resume and stop are separate controls. Session teardown must not let an old
   wake's callbacks stop a replacement.

`StartupAudio` bounds retained audio to 15 seconds and setup to 20 seconds; paced
drain has a separate calculated timeout. These are implementation bounds, not
end-to-end latency promises.

Browser Live uses a separate path: `createRealtime()` attaches the mic to the
`live-preroll` AudioWorklet and sends its Web Audio destination track over WebRTC.
The worklet holds the latest 10 seconds of PCM while the peer connects. Release
requires an applied SDP answer, a connected current peer, and the existing
`realtime.ready` control after that peer has sent its offer. Release drops an
all-quiet hold or trims to 150 ms before the first retained activity. Buffered
PCM drains in capture order at normal speed. The worklet detects quiet by RMS
and peak against a local adaptive floor; it skips incoming quiet after roughly
200 ms only while the FIFO drains. The browser can seed the worklet with the
last idle calibration from already-granted local capture. The worklet smooths
approximately 55 ms nonzero room-level RMS windows, rising over about two
seconds and falling faster; digital silence and speech-level windows do not
train the floor. Only local scalar level, floor, gate and lag diagnostics
(including FIFO state) reach the Monitor tab. Standby discards
the backlog and resumes the same sender
without the delay. Cold unsolicited replies do not open the mic. The browser
does not use the physical device's WS PCM startup protocol.

### Asynchronous voice follow-up

An authenticated integration can send an [asynchronous follow-up](api-transports.md#asynchronous-voice-follow-up)
to its selected device without an outstanding voice turn. The server binds
delivery and deduplication to that enrolled connection. A busy device can hold
a reply briefly; a lost route, replacement connection or new prompt during a
listening hold does not move the reply to another speaker.

![Voice follow-up and Fast Delegator result delivery paths](https://raw.githubusercontent.com/vauxr-ai/vauxr/develop/docs/diagrams/agent-followup.svg)

Pipeline and older Realtime devices receive WebSocket PCM. The server paces
against a rolling estimate of buffered audio and waits for its estimated drain
before `audio.end(follow_up=true)`, which can resume a warm mic. Firmware does
not acknowledge WS playback drain; short clips or tails below its buffering
threshold can remain queued until `audio.end`. Only a Realtime device that
advertises `realtime.followup` in its authenticated hello uses native Live speech. Cold wakes negotiate a new peer without prompt pre-roll; warm wakes reuse
the peer. The server waits for readiness and output drain rather than treating
a wake or media connection as completed playback. Once attempted, native delivery
does not fall back to WebSocket PCM. If the device later closes the peer after
its warm idle timeout, it can report `warm_taper_expired` as a
[stop diagnostic](api-transports.md#realtime-stop-diagnostics).
That reason does not affect cleanup.

**Fast Delegator results are not unsolicited follow-ups.** While the originating
Pipeline conversation is open, `ReplyOrigin` keeps speech on that transport.
WebRTC waits for the acknowledgment's output to drain and a gap in active speech,
then sends the result through existing TTS with `PipelineResultFrame`. Passive
listening does not block it. WebSocket Pipeline uses its normal `0x02` reply audio
before `audio.end` or during the same passive follow-up conversation.

After the originating conversation closes, the host can use the announcement
queue on the same device connection if the route is still valid. A replaced
connection or conversation does not inherit the result. Once the native
transport takes a result, interruption does not requeue it for announcement.
Queue acceptance is not delivery; native WebRTC output drain and WebSocket
audio sent are transport outcomes, not proof the listener heard the result.

### Segmentation and speech selection

Pipeline turns resolve a speech selection at turn start. Deployments/endpoints
are server-owned; management clients select IDs. See
[speech configuration](https://github.com/vauxr-ai/vauxr/blob/develop/docs/configuration.md) for inheritance and readiness limits.
Realtime segmentation settings in `devices/settings.py` currently return shared
defaults despite accepting `device_id`: idle segmentation is 1000 ms, sentence
segmentation takes precedence if enabled. The shared default taper is 8000 ms
active-idle and 180000 ms warm-quiet. These are not currently per-device overrides.

## OpenClaw boundary

Two transports are distinct:

- **Direct:** `plugins/connectors/openclaw/client.py` connects outbound to the native OpenClaw gateway
  (`chat.send` / chat events), with gateway credentials and device session mapping.
- **Plugin:** `vauxr-openclaw` connects inbound to **`/agent`**, sends `agent.auth`,
  and waits for `agent.ready`. Standard connector turns use `agent.transcript` and
  `agent.response.delta/end/error` with device/run correlation. Live and Fast Delegator
  with an enrolled OpenClaw target share `agent.realtime.request/result`. The server binds admission
  to the authenticated peer and routing identity, not just a client-provided ID.

Local cancellation of a waiting realtime operation removes its waiter; it does
not send backend cancellation (`AgentServer.realtime_request`). Do not assume
media teardown means an agent/tool operation was cancelled remotely. Direct chat
also lacks an overall response deadline and does not race device abort; output
ownership suppresses stale writes but does not guarantee abandoned-work cleanup.
A failed delayed direct reconnect can stop retries.

## Run, package and verify

Install the package for Python 3.12, then run `python3 -m vauxr`
or the installed `vauxr` command. `python3 -m server` is a pre-package command and
is no longer the entrypoint. Build the UI with `npm run build -w web-client`;
the backend resolves `web-client/dist` relative to its working directory.

`pyproject.toml` packages `src/vauxr`. Realtime is enabled by default for native
installs using the optional extra pinned to Pipecat 1.9.0. The default Docker
image installs WebRTC and ACME support, builds the UI, and runs as UID/GID
100:101 to preserve older volume ownership. The optional Docker setup uses bridge networking
with WebRTC explicitly disabled and connects to separately managed speech services.
See the [quick start](start.md) for installation and the [repository README](https://github.com/vauxr-ai/vauxr/blob/develop/README.md#quick-start) for Docker and TLS setup.

CI runs backend tests with realtime dependencies, requires non-skipped media-authority
coverage, and runs web unit tests, container ownership smoke, design gates and
Playwright domain jobs. Run the full browser suite in CI.

Pipeline text queues are unbounded; ordered synthesis is not producer backpressure.
STT upload drain is outside its connection/transcript timeouts, and resampling uses
stateful filtering with chunk-local interpolation rather than chunk-invariant rate
conversion. STT failure does not always emit `audio.end`. These are current limits,
not guarantees of end-to-end cancellation or terminal control.

Enrollment/lifecycle/integration share one global 60-request/minute admission budget.
Firmware ACK retries are bounded; server ACK idempotency alone cannot guarantee
recovery from repeated lost replies. Physical pairing proves key possession and a
matching-code ceremony, not hardware attestation or independent dual approval.
Revocation tombstones survive credential-record restoration, not arbitrary full
snapshot rollback. Generic LAN-mode integration APIs and provisioning differ in
transport-boundary enforcement; see [owner authentication and provisioning](api-http-auth.md).

### Guided physical-device pairing

The enrollment proof response can carry server-synthesized welcome and code
announcements using the global default TTS provider/voice. The physical device
plays the welcome, then a short Action-button release speaks the code. Further
short presses repeat the same code until the existing five-minute window ends
or enrollment finishes. Code/audio remain in RAM only; approved credentials
still follow the existing signed redemption and durable-save flow.

The portal's **Pairing and access → Edit pairing messages** stores `intro` and
`code` overrides in the data directory's `pairing-overrides.json`. Without an
override, Vauxr uses `pairing.prompts` from `config.json`. Owner-session/CSRF-protected POSTs
to `/api/enrollment/v1/prompts` and `/save-prompts` read/write these settings.
The welcome is limited to 400 characters and must not contain `{code}`; the
code announcement is limited to 200 characters and must contain `{code}` once.
Codes contain exactly four digits. Each digit is expanded to a spoken word,
including leading zeros. The five-attempt limit and five-minute expiry remain. The portal
collects the matching code once and performs the existing initiate/approve
requests on one explicit approval click; both server checks remain in place.

Firmware opts in on the signed `/prove` request using
`Accept: application/vnd.vauxr.pairing-audio`. The response is `VPA1`, a 32-bit
little-endian JSON byte length, a 32-bit little-endian welcome PCM byte length,
the usual UTF-8 proof JSON (plus `guided: true` and `intro_text`), welcome PCM,
and code PCM. Both clips are 16 kHz mono S16LE, bounded to 40 and 20 seconds
respectively. The JSON prefix is bounded to 4096 bytes. Synthesis uses at most
two concurrent slots and a 35-second timeout; busy/unavailable speech returns
JSON with the same guided flow and a local USB-console fallback. Audio has no
public URL and is not persisted or logged. Legacy clients receive the unchanged
JSON proof response. All responses retain `Cache-Control: no-store`.

## Why these boundaries matter

### Selection is not authority or readiness

Routing metadata answers *which agent*, speech configuration answers *which
deployment*, and credentials answer *who may act*. They are separate stores and
checks. This means a visible agent/provider can still be unavailable, and removing
a display entry is not a substitute for credential retirement. Pipeline speech
selections are frozen per turn: configuration changes affect later work rather
than mutating a deployment halfway through its response. Device overrides layer
on agent/global policy; they cannot enable voice for a chat-only agent.

### Sent, consumed and heard are different observations

```mermaid
flowchart LR
    A[Agent text] --> S[Serial synthesis]
    S --> B[Output buffer]
    B --> T[Transport writes]
    T --> C[Consumption accounting]
    C -. physical acceptance .-> H[Audible playback]
```

A completed synthesis or send does not prove the speaker played the reply. The
realtime path tracks media consumption and response boundaries before follow-up
transitions. Startup separately waits for a bound consumer and provider readiness;
opening a peer alone is insufficient. The prefill buffer absorbs an initial burst
without changing downstream pacing; it cannot compensate for a producer that
remains slower than playback.

### Cancellation is ownership transfer, not rollback

A reconnect or replacement turn can leave old callbacks completing later. Registry
entry and abort-handle identity prevent those callbacks from clearing or resuming
a new owner's session. Authority teardown retains even superseded transports so
revocation can still close them. These local guarantees do not undo an external
tool action or prove remote cancellation. After a lost response, inspect actual
state before retrying.

### The portal is not an arbitrary execution environment

Owner management and enrolled browser voice use different credentials. Browser
text chat and conversation-agent selection require both a valid owner session
and proof of the enrolled browser identity. Browsing Settings or selecting an
agent to inspect does not send page content to the conversation agent.

For guided practice, see the [tutorial](tutorial.md). For wire contracts, see the [API reference](api.md)
and [transport reference](api-transports.md).
