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

## Device Enrollment (v1)

`@vauxr/sdk` includes the canonical Ed25519 enrollment v1 cryptographic flow for both browsers and Node 20+ (via WebCrypto `globalThis.crypto.subtle`).

### Out-of-Band Enrollment (Node, Electron, External Apps)

```ts
import { enrollDevice, createMemoryCredentialStore } from "@vauxr/sdk";

const store = createMemoryCredentialStore(); // Or implement CredentialStore for file/DB persistence
const controller = new AbortController();

const identity = await enrollDevice({
  serverUrl: "https://vauxr.local",
  name: "Desktop Voice Assistant",
  store,
  pollIntervalMs: 2000,
  signal: controller.signal,
  onApprovalRequired: ({ userCode, verificationUrl, expiresAt }) => {
    console.info(`Approve code ${userCode} at ${verificationUrl} before ${new Date(expiresAt * 1000).toISOString()}`);
  },
});

// identity.deviceId and identity.token are now ready for VauxrClient.connect()
```

### Same-Origin Owner Browser Enrollment

Pass `autoApprove: true` when the caller already has an authenticated same-origin owner session cookie:

```ts
import { enrollDevice, createBrowserCredentialStore } from "@vauxr/sdk";

const identity = await enrollDevice({
  serverUrl: location.origin,
  name: "Browser voice",
  store: createBrowserCredentialStore(),
  autoApprove: true,
  post: ownerPost, // Same-origin owner cookie + CSRF JSON POST helper
});
```

### Pluggable `CredentialStore`

Implement `{ get(), set(identity), clear() }` to persist `DeviceIdentity` (key pair, `deviceId`, `token`, and `pendingRedemption`) in any async backend. Built-in implementations:

- `createBrowserCredentialStore()` — IndexedDB with strict durability and readback verification
- `createMemoryCredentialStore()` — in-memory store for tests and headless runtimes

### Handling Revocation (WebSocket Close Code `4003`)

When a device credential is revoked on the server, the device WebSocket closes with terminal code `4003` and stops reconnecting. Use `onRevoked` with `createRevocationHandler` to clear stored credentials and prompt or trigger re-enrollment:

```ts
import { VauxrClient, createRevocationHandler } from "@vauxr/sdk";

const client = new VauxrClient({
  onRevoked: createRevocationHandler({
    store,
    onReenrollRequired: () => {
      console.warn("Device authorization revoked; re-enrollment required.");
    },
  }),
});
```

## Exports

- `VauxrClient`, `VauxrState` — high-level device session, turn lifecycle, and state machine
- `enrollDevice`, `recoverPendingEnrollment`, `buildEnrollmentTranscript`, `signEnrollmentTranscript`, `generateDeviceKeyPair` — enrollment v1 cryptographic flow and protocol helpers (also available at `@vauxr/sdk/enrollment`)
- `createBrowserCredentialStore`, `createMemoryCredentialStore` — pluggable `CredentialStore` implementations
- `handleDeviceRevocation`, `createRevocationHandler`, `isRevocationCloseCode`, `DEVICE_REVOKED_CLOSE_CODE` — WS `4003` revocation handling
- `createWebAudioAdapter` — default Web Audio capture and PCM playback (`AudioAdapter`)
- `createSocket` — low-level device WebSocket client
- `createRealtime` — WebRTC live/pipeline media helper
- `SpeechSegmenter` — configurable 16 kHz Int16 PCM utterance endpointing (`silenceMs`, `maxDurationMs`, `rmsThreshold`, defaulting to `700` ms / `30` s)
- `ABORT_MESSAGE`, `DEFAULT_FOLLOW_UP_WINDOW_MS`, `createFollowUpWindow` — WebSocket voice turn cancellation and 12 s follow-up window helpers
- `localWakeWord`, `supportsLocalWake`, `installWakePack`, `WakePackNeeded`, `normalizeWakePhrase`, `loadWakePhrase`, `saveWakePhrase` — optional Chrome on-device Web Speech API wake-word adapter and phrase helpers
- `createIdentifiedHumanTracker`, `parseIdentifiedHumanControl` — non-React speaker-ID event tracker (`human.identified` → `human` + `activeHumans`)
- `encodeWavBytes`, `encodePcm16ToWavBase64`, `downsampleTo16k`, `bytesToBase64`, `ENROLL_SAMPLE_RATE` — pure TypeScript 16 kHz mono PCM16 WAV encoding helpers
- `createMicHistory`, `MIC_HISTORY_MS` — bounded rolling microphone telemetry history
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
