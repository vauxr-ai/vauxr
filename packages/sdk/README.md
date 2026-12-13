# @vauxr/sdk

The Vauxr platform SDK for JavaScript and TypeScript. Ships browser voice device support with WebSocket/WebRTC transports and Web Audio adapters.

For full documentation, see [vauxr.ai/docs](https://vauxr.ai/docs).

## Installation

```bash
npm install @vauxr/sdk
```

## Quickstart

Pass an existing button, an enrolled device ID, and its scoped credential. The example uses the built-in Web Audio adapter; wait for `IDLE`, click to speak, then click again to finish. Call `disconnect()` when removing the UI.

```ts
import { VauxrClient, VauxrState } from "@vauxr/sdk";

export function connectVoice(
  button: HTMLButtonElement,
  url: string,
  deviceId: string,
  credential: string,
) {
  const client = new VauxrClient({
    onState: (state) => console.info(state),
    onTranscript: (text) => console.info(text),
    onError: (error) => console.error(error),
  });

  button.onclick = () =>
    client.state === VauxrState.LISTENING
      ? client.endUtterance()
      : void client.action().catch(console.error);

  client.connect(url, deviceId, credential);
  return client;
}
```

Use an absolute `ws://` or `wss://` URL ending in `/device`, without credentials, query, or fragment. Use HTTPS (with WSS) or `localhost` for browser media access. Unexpected connection loss releases media and retries with jittered exponential backoff (`reconnect: false` to opt out).

## Exports

- `VauxrClient`, `VauxrState` — high-level device session, turn lifecycle, and state machine
- `createWebAudioAdapter` — default Web Audio capture, PCM playback, and cues (`AudioAdapter`)
- `createSocket` — low-level device WebSocket client
- `createRealtime` — WebRTC live/pipeline media helper
- `observePlayback`, `realtimeDiagnostics` — playback and realtime diagnostics helpers

## Methods

| Method | What it does |
| --- | --- |
| `connect(url, deviceId, token)`, `disconnect()` | Open or close the device session and release media/wake detection. |
| `setMode("pipeline" | "live")` | Select turn behavior; changing mode cancels the current turn. |
| `action()` | Start from idle/follow-up, resume from Standby, or cancel an active turn. |
| `endUtterance()`, `cancel()` | Finish Pipeline capture or abort an active turn in either mode. |
| `setMicrophoneMuted(boolean)` | Block new Action capture and wake arming; cancels active turn when enabled. |
| `armWake(onWake?, onError?)`, `disarmWake()` | Start or abort an optional `WakeWordAdapter`. |
| `button(gesture)` | Report `double_press`, `triple_press`, or `long_press` after authentication. |
| `setVolume(volume, muted?)` | Set output volume (0–100) and optionally output mute. |

## Adapters & Worklets

Pass custom `audio` or `wakeWord` adapters in `VauxrClientOptions`. If your bundler does not serve the PCM worklet beside the package module, serve `@vauxr/sdk/pcm-capture.worklet.js` as a static asset and pass its URL to `createWebAudioAdapter({}, workletUrl)`.

## Documentation

- [Vauxr Documentation](https://vauxr.ai/docs)
- [Browser Client Guide](https://github.com/vauxr-ai/vauxr/blob/develop/docs/site/browser-client.md)
- [Browser Audio Guide](https://github.com/vauxr-ai/vauxr/blob/develop/docs/site/browser-audio.md)
- [Hands-Free Wake Guide](https://github.com/vauxr-ai/vauxr/blob/develop/docs/site/browser-wake.md)
