# @vauxr/sdk

The Vauxr platform SDK for JavaScript and TypeScript. The current package
ships browser voice device support: transport and media adapters, with enrollment,
UI and retry left to your app. This browser API is the counterpart to the
`vauxr_client` ESP-IDF component. Dedicated HTTP and agent subpaths are not
included in this version.

## Quickstart

From the Vauxr checkout root, run `npm ci` and `npm run build -w @vauxr/sdk`.
The built ESM, TypeScript declarations and PCM worklet are in `dist/` inside the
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
Handle synchronous connection errors at the call site. If the client can't reach
`IDLE`, check the endpoint and enrollment before diagnosing audio. A Standard
reply also needs a configured agent and speech services. Don't put device
credentials in source, query strings or console logs.

## Methods

| Method | What it does |
| --- | --- |
| `connect(url, deviceId, token)`, `disconnect()` | Open the device session; or close it and release media and wake detection. The host owns retry. |
| `setMode("standard" \| "live")` | Select transport for the next turn; changing mode cancels the current one. Standard is the default. |
| `action()` | Start from idle or follow-up, resume from warm quiet, or cancel an active turn. Call directly from a user gesture when browser media needs unlocking. |
| `endUtterance()`, `cancel()` | Finish Standard capture and request a reply, or abort and stop local media. |
| `setMicrophoneMuted(boolean)` | Block new Action capture and wake arming; enabling mute cancels the active turn without changing output mute. |
| `armWake(onWake?, onError?)`, `disarmWake()` | Start or abort an optional detector. The default wake callback calls Action; the host decides when to rearm. Handle rejected startup promises. |
| `button(gesture)` | Report `double_press`, `triple_press` or `long_press` after authentication; the host interprets press timing. |
| `setVolume(volume, muted?)` | Set output volume (0–100) and optionally output mute; report volume to the server when authenticated. |

## Events and states

Read `client.state` for the current value. Optional constructor callbacks are
`onState(state)` on state changes, `onTranscript(text)` for transcript text,
`onControl(message)` for incoming socket controls, and `onError(error)` for
reported failures. Handle method throws and rejected promises separately.

| States | Meaning |
| --- | --- |
| `DISCONNECTED`, `CONNECTING`, `IDLE` | Offline, opening a device or Live connection, or ready for a turn. |
| `LISTENING`, `LISTENING_REALTIME` | Standard or Live listening. |
| `PROCESSING`, `SPEAKING` | Waiting for the reply or playing it. |
| `FOLLOW_UP`, `WARM_QUIET` | Follow-up is available or waiting on mic permission; or a Live peer is briefly retained with capture paused. |
| `ANNOUNCING`, `ERROR` | Playing addressed audio outside the normal reply, or reporting a connection or realtime error. |

## Adapters

Pass an `audio` or `wakeWord` adapter in the `VauxrClient` constructor options.
If your bundler does not serve the PCM worklet beside the package module, serve
the exported `@vauxr/sdk/pcm-capture.worklet.js` as a static asset and pass its
served URL as the second argument to `createWebAudioAdapter({}, workletUrl)`.

- **`AudioAdapter`** replaces Standard capture, PCM playback and cues. The
  default is `createWebAudioAdapter()`. Capture uses signed 16-bit mono PCM at
  16 kHz via `AudioCaptureOptions.onPcmChunk`; playback rate is set separately
  before queuing decoded PCM. Live uses browser WebRTC and media APIs, not the
  Standard capture adapter.
- **`WakeWordAdapter`** is optional. Its async `start({ signal, onWake, onError })`
  resolves once armed and must release its microphone on abort. The package
  does not bundle a detector or speech model. The Vauxr Voice Assistant adds local
  English recognition on supported Chrome. Power on in a hands-free mode and
  choose **Install English speech pack** if Chrome offers it. The default is
  **hey vauxr**; change it under **Wake phrase** (stored only in this browser).
  The Voice Assistant never installs automatically or falls back to hosted wake
  recognition. Use Action when wake is unavailable. A cross-browser WASM
  detector is future work, not bundled with this package.

See the [browser client guide](https://github.com/vauxr-ai/vauxr/blob/develop/docs/site/browser-client.md)
for transport selection, enrollment boundaries and debugging.
