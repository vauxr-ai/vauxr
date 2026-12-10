# @vauxr/sdk

The Vauxr platform SDK for JavaScript and TypeScript. The current package
ships browser voice device support: transport and media adapters, with enrollment,
UI left to your app. This browser API is the counterpart to the
`vauxr_client` ESP-IDF component. Dedicated HTTP and agent subpaths are not
included in this version.

## Quickstart

From the Vauxr checkout root, run `npm ci` and `npm run build -w @vauxr/sdk`.
The built ESM, TypeScript declarations and PCM worklets are in `dist/` inside the
package. The in-repository web app resolves the package through npm workspaces.
For a separate app, `npm pack -w @vauxr/sdk` builds a local tarball you can
install by file path. This workflow does not require a registry release.

Pass an existing button, an enrolled device ID and its scoped credential.
The example uses the built-in Web Audio adapter; see [Adapters](#adapters) if
your bundler needs a separate PCM worklet URL. Wait for `IDLE`, click to speak,
then click the same button to finish. Call `disconnect()` when removing the UI.

```ts
import { VauxrClient, VauxrState } from "@vauxr/sdk";

export function connectVoice(button: HTMLButtonElement, url: string, deviceId: string, credential: string) {
  const client = new VauxrClient({
    onState: state => console.info(state),
    onTranscript: text => console.info(text),
    onError: error => console.error(error),
  });
  button.onclick = () => client.state === VauxrState.LISTENING
    ? client.endUtterance() : void client.action().catch(console.error);
  client.connect(url, deviceId, credential);
  return client;
}
```

Use an absolute `ws://` or `wss://` URL ending in `/device`, without credentials,
query or fragment. Use HTTPS (with WSS) or localhost for browser media access.
Unexpected connection loss releases media and retries with jittered exponential backoff (starting with a 1-second ceiling, doubling to a 15-second ceiling by default). The client remains `CONNECTING` until an authenticated hello returns it to `IDLE`. Authorization failures and revocation stop retries. Configure `reconnect: false` to opt out, or `reconnect: { initialDelayMs: 1000, maxDelayMs: 15000 }` to set bounds. Explicit `disconnect()` cancels any pending retry. A wake detector armed at transport loss is rearmed after authentication unless the host disarms it. Handle synchronous connection errors at the call site. If the client can't reach
`IDLE`, check the endpoint and enrollment before diagnosing audio. A Pipeline
reply also needs a configured agent and speech services. Don't put device
credentials in source, query strings or console logs.

## Methods

| Method | What it does |
| --- | --- |
| `connect(url, deviceId, token)`, `disconnect()` | Open the device session; or close it and release media and wake detection. Unexpected disconnects retry by default; explicit disconnect cancels retries. |
| `setMode("pipeline" \| "live")` | Select turn behavior; changing mode cancels the current turn. Read the selected `client.mode` (`VauxrMode`); Pipeline is the default. |
| `action()` | Start from idle or follow-up, resume from Standby, or cancel an active turn. Call directly from a user gesture when browser media needs unlocking. |
| `endUtterance()`, `cancel()` | Finish Pipeline capture and request a reply; in Live this method does nothing (server VAD ends the turn). Use `cancel()` to abort in either mode. |
| `setMicrophoneMuted(boolean)` | Block new Action capture and wake arming; enabling mute cancels the active turn without changing output mute. |
| `armWake(onWake?, onError?)`, `disarmWake()` | Start or abort an optional detector. The default wake callback calls Action; the host decides when to rearm. Handle rejected startup promises. |
| `button(gesture)` | Report `double_press`, `triple_press` or `long_press` after authentication; the host interprets press timing. |
| `setVolume(volume, muted?)` | Set output volume (0–100) and optionally output mute; report volume to the server when authenticated. |

## Events

Set optional callbacks in the constructor. Handle method throws and rejected
promises separately.

| Callback | When it runs |
| --- | --- |
| `onState(state)` | The device state changes. Read `client.state` at any time. |
| `onTranscript(text)` | Transcript text arrives: Pipeline user transcription or the updated Live transcript. |
| `onControl(message)` | The device WebSocket delivers a control message, including `audio.end` and its follow-up flag. |
| `onError(error)` | The client reports a connection, media or server failure. |

## States

`VauxrMode` and `client.mode` use `"pipeline"` or `"live"`. Existing calls to
`setMode("standard")` or `createRealtime(send).start(id, token, "standard")`
still select Pipeline. The wire and server settings retain `"standard"`.

Mode and state are independent: `LISTENING` is the same state in Pipeline and
Live. `VauxrClient.action()` starts Pipeline turns over the device WebSocket
and Live turns over WebRTC. The Voice Assistant can also run Pipeline voice
over WebRTC: a host that owns the device socket and turn lifecycle can call
`createRealtime(send).start(deviceId, token, "pipeline")` and pass authenticated
device control frames to the helper's `control()` method.

| State | Meaning |
| --- | --- |
| `DISCONNECTED` | No device connection. |
| `CONNECTING` | Opening or retrying the device connection, or awaiting microphone permission. |
| `IDLE` | Connected and ready for Action, with no conversation microphone or retained peer. |
| `LISTENING` | Capturing speech in the selected mode, or negotiating a Live connection. |
| `PROCESSING` | A Pipeline utterance has ended and the reply has not started. |
| `SPEAKING` | Playing the current turn's reply. |
| `FOLLOW_UP` | The microphone is open for the next utterance. Live keeps it open when the server allows follow-up. |
| `STANDBY` | The conversation microphone is off and a Live peer is retained. It expires after the server's `taper.t_idle2_ms` window (default 180,000 ms). Action resumes a paused sending peer or opens a sending peer if the retained peer was receive-only. |
| `ANNOUNCING` | Playing or preparing addressed audio outside the current turn. |
| `ERROR` | A connection or Live media failure needs attention. |

The quickstart is Pipeline push-to-talk. The standalone SDK does not reopen
the Pipeline microphone from an `audio.end` follow-up flag: it returns to
`IDLE`, where the next Action starts capture. The Voice Assistant's Pipeline
Hands-Free mode can instead keep capture open for a bounded follow-up.

## Live microphone startup

A new Live Action (including the default wake-word callback) captures as soon as
the browser grants the microphone and starts Web Audio. It keeps up to the
newest 10 seconds in memory while the peer connects. Earlier audio is lost if
startup exceeds that window. After the gateway confirms this peer is ready, the
SDK drops an all-quiet buffer or keeps about 150 ms ahead of detected speech.
It sends the retained audio and new speech in order at normal speed. While
catching up, it omits incoming blocks under the adaptive quiet threshold after
about 200 ms of continuous quiet, preserving the onset of new speech. Direct audio resumes once
the backlog empties; continuous speech or background noise can keep it delayed.
Standby discards the backlog, and resuming the same peer starts fresh. Cancel, disconnect, and mic mute discard pending audio.
A cold unsolicited reply stays receive-only. Integrators can use
`client.realtime.watchMic(listener)` for local scalar microphone level, noise
floor, gate, queued duration and buffer state (`filling`, `holding`, `draining`
or `idle`); it does not enable capture.

Live requires AudioWorklet support. Release waits for a negotiated, connected
current peer and the gateway's existing `realtime.ready` control. Configure your
bundler to resolve the Live worklet asset relative to the SDK module, as with other
`new URL(..., import.meta.url)` assets. Audio before permission or AudioContext
startup cannot be recovered.

## Adapters

Pass an `audio` or `wakeWord` adapter in the `VauxrClient` constructor options.
If your bundler does not serve the PCM worklet beside the package module, serve
the exported `@vauxr/sdk/pcm-capture.worklet.js` as a static asset and pass its
served URL as the second argument to `createWebAudioAdapter({}, workletUrl)`.

- **`AudioAdapter`** replaces Pipeline capture, PCM playback and cues. The
  default is `createWebAudioAdapter()`. Capture uses signed 16-bit mono PCM at
  16 kHz via `AudioCaptureOptions.onPcmChunk`; playback rate is set separately
  before queuing decoded PCM. Live uses browser WebRTC and media APIs, not the
  Pipeline capture adapter.
- **`WakeWordAdapter`** is optional; the SDK does not ship a detector or speech
  model. Its async `start({ signal, onWake, onError })` resolves once armed and
  must release its microphone on abort.

See the [browser client guide](https://github.com/vauxr-ai/vauxr/blob/develop/docs/site/browser-client.md)
for mode selection, enrollment boundaries and debugging. Use the
[browser audio guide](https://github.com/vauxr-ai/vauxr/blob/develop/docs/site/browser-audio.md)
to serve the PCM worklet, and the
[hands-free wake guide](https://github.com/vauxr-ai/vauxr/blob/develop/docs/site/browser-wake.md)
for optional local detection.
