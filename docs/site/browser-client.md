# Build a browser voice client

Use `@vauxr/sdk`, the Vauxr platform SDK for JavaScript and TypeScript, to add
Vauxr device voice to a browser app. For the complete list of exported classes,
factories, options, and helpers, see the
[`@vauxr/sdk` API Reference](https://github.com/vauxr-ai/vauxr/blob/develop/packages/sdk/README.md#api-reference).
The current SDK ships the browser voice API, the counterpart to the
`vauxr_client` ESP-IDF component. Dedicated HTTP and agent subpaths are not
included. If you only want to try voice, use the Voice Assistant in the Vauxr
console instead.

## Start with Pipeline voice

1. Follow the [package quickstart](https://github.com/vauxr-ai/vauxr/blob/develop/packages/sdk/README.md#quickstart)
   to build from a checkout and wire up an existing button. For a separate app, the
   quickstart uses a local package tarball; no registry release is assumed.
2. Supply a separately enrolled device ID and its device-scoped credential.
   Enrollment, credential storage and reconnect policy belong to the host.
   Do not pass an owner or integration credential to `VauxrClient.connect()`.
3. Use a secure browser context (HTTPS or localhost) and a reachable
   `/device` WebSocket endpoint. Wait for `VauxrState.IDLE`, then start
   Action from a click and grant microphone permission.
4. Speak, then click the same button to call `endUtterance()`. With an agent and
   speech services configured, expect processing followed by a spoken reply.
   Call `disconnect()` when removing the device UI.

## Choose a mode

| Mode | What the client does | What your app does |
| --- | --- | --- |
| Pipeline (default) | Sends PCM over the authenticated device WebSocket and plays PCM replies. An `audio.end` follow-up flag can make the next Action available without opening the microphone automatically. | Decide when to end the utterance: a button or your own voice activity detection. |
| Live | Negotiates WebRTC through `/device/webrtc/offer`; the device WebSocket still carries device controls. Action can resume a paused peer in Standby. | Call `setMode("live")` before Action. Enable server realtime support and make the advertised media route reachable. Server voice activity detection ends turns; `endUtterance()` is a no-op in Live. |

Use `setMode("pipeline")` to return to Pipeline. The legacy `setMode("standard")`
input is still accepted, but `client.mode` reports `"pipeline"`. The server’s
stored mode and wire values are unchanged.

Both modes report `LISTENING`; read `client.mode` for the selected mode.

### In the Voice Assistant

**Pipeline + WebSocket** offers a choice of **Push-to-Talk**
or **Hands-Free** (the browser detects utterance boundaries via `SpeechSegmenter`).
**Pipeline + WebRTC** is hands-free: the gateway uses Silero to segment microphone RTP,
sends the result through STT → Agent → TTS, and plays the reply on WebRTC.
By default it ends an utterance after 700 ms of detected silence across all
WebRTC Pipeline devices, including when you interrupt a reply (barge-in),
unless overridden via `realtime.vad.stop_secs` (or
`realtime.vad_barge_in.stop_secs`) in `config.json`. This timing does not apply
to Live mode.

Use an agent supported by the WebRTC pipeline (OpenClaw integration or
LangChain), with STT and TTS configured. Pipeline keeps up to 10 seconds of
startup microphone input and sends it in order over RTP once the gateway's
Pipeline input is ready. On readiness, it drops an all-quiet buffer or keeps
about 150 ms before the first detected speech, then preserves pauses through
Silero's end-of-speech window before draining any remaining backlog during
sustained quiet.

**Live** automatically selects **WebRTC + Hands-Free**. To switch to
WebSocket, select **Pipeline** first. If the WebRTC media route is unavailable,
select WebSocket manually; Vauxr does not silently change the transport.

For both WebRTC modes, the Voice Assistant uses the signaling endpoint advertised
in the authenticated device hello (`realtime.offer_url`). It must resolve to the
console's HTTP(S) origin. Older servers that omit it use `/device/webrtc/offer`;
an invalid or cross-origin advertisement is rejected, not replaced with the default.

For either WebRTC mode, the Voice Assistant shows **You can start speaking**
after microphone samples reach the browser buffer, even before the peer is
ready, and **Listening** once the gateway can receive the audio. Both modes
need AudioWorklet support. Live keeps up to the latest 10 seconds. Once the
gateway confirms readiness, Live drops an all-quiet buffer or retains about 150 ms before the
first detected speech. The remaining speech and pauses are sent in order at
normal speed. During catch-up, incoming quiet is shortened after roughly 200 ms
using an adaptive noise threshold. Continuous speech or noise above the
threshold can keep the backlog from draining. Standby discards it.

The standalone SDK derives the Live offer endpoint from the device URL's HTTP(S) authority;
override it via `VauxrClientOptions.offerUrl` only when your deployment
requires a different endpoint. The host must handle connection failures;
select Pipeline explicitly when testing without WebRTC.

The package exposes standard media and wake adapter interfaces, plus the
lower-level `createSocket()` and `createRealtime()` helpers. Start with
`VauxrClient` unless you need to own the turn lifecycle yourself.
The Vauxr Voice Assistant adds voice activity detection, timed Action
gestures and the visual emulator. Those are Voice Assistant features, not behavior
you get by importing the package alone.

## Wire up device controls

- **Power:** use `connect()` and `disconnect()`. Render `client.state` and update
  it in `onState`. A typical Pipeline turn moves from `IDLE` to `LISTENING`,
  `PROCESSING`, `SPEAKING`, then back to `IDLE` in the standalone SDK.
  `IDLE` has no retained peer. `FOLLOW_UP` keeps the conversation microphone
  open for the next utterance; `STANDBY` pauses the microphone and retains the
  Live peer for up to `taper.disconnect_timeout_ms` (180,000 ms by default).
- **Action:** call `action()` to start, resume or interrupt. Use
  `button("double_press")`, `button("triple_press")` or `button("long_press")`
  to send a `device.button` event. The host measures the press timing;
  the server's configuration determines what the gesture does.
- **Mic and output:** `setMicrophoneMuted(true)` blocks wake and capture
  and cancels the active turn. `setVolume(volume, muted?)` changes output (0–100) and
  reports `device.status` when authenticated. The default client applies
  volume and output mute commands received through `device.control`.
- **Addressed audio:** ordinary PCM announcements or server-driven Live
  follow-ups are separate from starting a turn. The client handles
  `realtime.followup` using a retained peer for a warm path or a playback
  connection for a cold path, subject to the server's request and client state.
- **Custom media and wake:** inject an `AudioAdapter` for Pipeline PCM and
  cues, or a `WakeWordAdapter` for detection. Call `armWake()` when ready
  to listen for the wake word, and `disarmWake()` when leaving that state.
  The wake adapter must release its microphone when aborted.

## Add browser audio or hands-free wake

- [Serve the browser PCM worklet](browser-audio.md), including Vite and plain static hosting.
- [Set up optional hands-free wake](browser-wake.md), including the Voice Assistant's
  Chrome speech-pack flow and the SDK's adapter lifecycle.

## Browser startup chime

In **Devices**, open this browser’s device and use **Device features → Startup
chime** to mute or restore its power-on sound. The setting defaults to on and does not
change other sound effects or physical devices. The chime also respects the
global Sound Effects control. Automatic reconnects never replay it.

## Use Chat and the session log

The minimized Voice Assistant keeps Power, the LED-ring push button, and Mic
mute available. Select **Expand Voice Assistant** to reach Chat, agent
selection, and session status. When you use **Talk** on an agent, the browser
keeps compatible voice overrides. If they conflict, it switches to the agent's
voice defaults only if those defaults can run on this browser. The browser's
output gain and physical device settings are unchanged.

In Pipeline mode, Chat keeps a bounded rolling history of spoken and typed
messages and agent replies in the order they arrive.

Expand **Chat** in the Voice Assistant to read voice transcripts or send a
text message. Chat labels your speech and typed messages **You:** and replies
**Agent:**. The single-line field sits below the transcript. Select **Send
text** or press Enter after finishing any input-method composition. Chat opens
at the latest message and follows updates until you scroll up. Scroll back to
the bottom to resume following.

**Thinking** is a Pipeline voice state. Live shows listening, speaking,
announcement playback, or Standby without switching to Thinking when
transcripts arrive.

Select **Show log** to open the browser session log below the center workspace
on desktop or at the bottom of the Voice Assistant on mobile. Use **Copy**,
**Clear**, or **Close Log** in the header. Drag the top separator, or focus it
and use the Up and Down arrow keys to resize.

## Troubleshoot by boundary

| Symptom | Check |
| --- | --- |
| Action stays unavailable | Check `/device`, TLS and the enrolled ID/credential pair. Owner login does not authenticate a device. |
| Action cannot open the microphone | Check secure context, site permission and microphone mute. Start Action directly from a user gesture. |
| Pipeline records but never replies | Check that the host calls `endUtterance()` and that STT, agent routing and TTS are configured. |
| Live fails but Pipeline works | Check realtime server support, the offer endpoint and ICE/media reachability. |
| Voice works but wake does not | The package has no built-in detector. Use supported Chrome and install the on-device English speech pack from the Voice Assistant if offered. Otherwise use Action. |

For wire messages and frame types, see the
[device transport reference](api-transports.md).
