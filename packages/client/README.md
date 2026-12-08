# @vauxr/client

Build a browser voice device for Vauxr with TypeScript and ESM. This package is
the browser counterpart to the `vauxr_client` ESP-IDF component. It handles
device transport and media; your app handles enrollment, UI and retry.

## Quickstart

From the Vauxr checkout root, run `npm ci` and `npm run build -w @vauxr/client`.
The built ESM, TypeScript declarations and PCM worklet are in `dist/` inside the
package. The in-repository web app resolves the package through npm workspaces.
For a separate app, `npm pack -w @vauxr/client` builds a local tarball you can
install by file path. This workflow does not require a registry release.

Call this function with an already enrolled device ID and its scoped
credential. Use HTTPS or localhost for browser media access. Wait for
`IDLE`, then click Action, speak, and click Finish to send the utterance.

```ts
import { VauxrClient, VauxrState, type AudioAdapter, type WakeWordAdapter } from "@vauxr/client";

export function mountVoice(
  root: HTMLElement,
  deviceUrl: string,
  deviceId: string,
  deviceCredential: string,
  adapters: { audio?: AudioAdapter; wakeWord?: WakeWordAdapter } = {},
) {
  const action = document.createElement("button");
  const finish = document.createElement("button");
  const powerOff = document.createElement("button");
  const status = document.createElement("p");
  const transcript = document.createElement("p");
  action.textContent = "Action";
  action.disabled = true;
  finish.textContent = "Finish";
  finish.disabled = true;
  powerOff.textContent = "Disconnect";
  status.textContent = VauxrState.DISCONNECTED;
  root.append(action, finish, powerOff, status, transcript);

  const showError = (error: Error) => { status.textContent = error.message; };
  const client = new VauxrClient({
    ...adapters,
    onState(state) {
      status.textContent = state;
      action.disabled = ![VauxrState.IDLE, VauxrState.FOLLOW_UP].includes(state);
      finish.disabled = state !== VauxrState.LISTENING;
    },
    onTranscript(text) { transcript.textContent = text; },
    onError: showError,
  });
  action.onclick = () => { void client.action().catch(showError); };
  finish.onclick = () => client.endUtterance();
  powerOff.onclick = () => client.disconnect();
  try {
    client.connect(deviceUrl, deviceId, deviceCredential);
  } catch (error) {
    showError(error instanceof Error ? error : new Error(String(error)));
  }
  return () => {
    client.disconnect();
    for (const element of [action, finish, powerOff, status, transcript]) element.remove();
  };
}
```

Use an absolute `ws://` or `wss://` URL ending in `/device`, without credentials,
query or fragment. An HTTPS page should use WSS. If the client can't reach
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

Pass an `audio` or `wakeWord` adapter in the quickstart's optional final argument.
If your bundler does not serve the PCM worklet beside the package module, serve
the exported `@vauxr/client/pcm-capture.worklet.js` as a static asset and pass its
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
