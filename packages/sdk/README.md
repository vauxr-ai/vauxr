# @vauxr/sdk

The Vauxr platform SDK for JavaScript and TypeScript. Ships browser voice device support with WebSocket/WebRTC transports, Web Audio adapters, utterance segmentation, wake-word detection, speaker-ID tracking, and Ed25519 device enrollment.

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

## API Reference

All symbols below are exported from `@vauxr/sdk` (enrollment helpers are also exported from `@vauxr/sdk/enrollment`).

### Client & State

- **`VauxrClient`** (`new VauxrClient(options?: VauxrClientOptions)`): High-level device session, turn lifecycle, and state machine.
  - Options: `audio` (`AudioAdapter`), `wakeWord` (`WakeWordAdapter`), `reconnect` (`boolean`), `onState`, `onTranscript`, `onReply`, `onControl`, `onError`, `onRevoked`, `onInputLevel`, `onLog`.
  - Methods:
    - `connect(url, deviceId, token)` / `disconnect()` — open or close the device session and release media/wake detection.
    - `setMode("pipeline" | "live")` — select turn behavior; changing mode cancels the current turn.
    - `action()` — start from idle/follow-up, resume from Standby, or cancel an active turn.
    - `endUtterance()` / `cancel()` — finish Pipeline capture or abort an active turn in either mode.
    - `setMicrophoneMuted(muted)` — mute/unmute outbound microphone audio and block new Action capture or wake arming without disconnecting or aborting an active turn.
    - `armWake(onWake?, onError?)` / `disarmWake()` — start or abort an optional `WakeWordAdapter`.
    - `button(gesture)` — report `"double_press"`, `"triple_press"`, or `"long_press"` after authentication.
    - `setVolume(volume, muted?)` — set output volume (`0`–`100`) and optionally output mute.
- **`VauxrState`**: Enum of client lifecycle states (`DISCONNECTED`, `CONNECTING`, `IDLE`, `LISTENING`, `PROCESSING`, `SPEAKING`, `STANDBY`).

### Voice Segmentation & Follow-up

- **`SpeechSegmenter`** (`new SpeechSegmenter(options?: SpeechSegmenterOptions)`): 16 kHz Int16 PCM utterance endpointing for hands-free WebSocket capture.
  - Options & default constants:
    - `sampleRate` — `DEFAULT_SEGMENTER_SAMPLE_RATE` (`16000` Hz)
    - `silenceMs` — `DEFAULT_SEGMENTER_SILENCE_MS` (`700` ms)
    - `maxDurationMs` — `DEFAULT_SEGMENTER_MAX_DURATION_MS` (`30000` ms)
    - `rmsThreshold` — `DEFAULT_SEGMENTER_RMS_THRESHOLD` (`0.018`, normalized `0..1`)
    - `preRollMs` — `DEFAULT_SEGMENTER_PRE_ROLL_MS` (`300` ms)
    - `onsetMs` — `DEFAULT_SEGMENTER_ONSET_MS` (`200` ms)
  - Members:
    - `active: boolean` — `true` while inside an active utterance.
    - `push(pcm: Int16Array, start: () => void, send: (pcm: Int16Array) => void, end: () => void)` — feed PCM frames and invoke callbacks on onset, active frames, and silence/max-duration end.
    - `reset()` — clear pre-roll, counters, and active state.
- **`createFollowUpWindow(defaultWindowMs = DEFAULT_FOLLOW_UP_WINDOW_MS)`** → `FollowUpWindow`: Manages the bounded post-reply follow-up listening timer (`DEFAULT_FOLLOW_UP_WINDOW_MS = 12000` ms).
  - `active: boolean` — whether a follow-up expiry timer is armed.
  - `arm(onExpire: () => void, windowMs?: number)` — arm or re-arm the expiry timer.
  - `cancel()` — clear any pending expiry timer.
- **`ABORT_MESSAGE`**: Canonical WebSocket cancellation payload (`{ type: "abort" }`).

```ts
import { SpeechSegmenter, createFollowUpWindow } from "@vauxr/sdk";

const segmenter = new SpeechSegmenter({ silenceMs: 700, maxDurationMs: 30_000 });
const followUp = createFollowUpWindow();

// Feed 16 kHz Int16Array frames from capture:
segmenter.push(
  pcm,
  () => { followUp.cancel(); socket.sendVoiceStart(); },
  (frame) => socket.sendAudioFrame(frame),
  () => socket.sendJson({ type: "voice.end" }),
);
```

### Wake Word

- **`createLocalWakeWord(phrase?: () => string)`** → `WakeWordAdapter`: Optional Chrome on-device Web Speech API wake-word adapter. Rejects with `WakePackNeeded` if the browser language pack is not installed.
- **`WakePackNeeded`**: `Error` subclass thrown when on-device speech recognition requires installing a language pack.
- **`supportsLocalWake()`** → `boolean`: Checks browser support for on-device speech recognition.
- **`installWakePack()`** → `Promise<InstallWakePackResult>`: Prompts the browser to install the required on-device recognition pack.
- **Phrase helpers**: `defaultWakePhrase` (`"hey vauxr"`), `wakePhraseLimit` (`64`), `normalizeWakePhrase(value)`, `loadWakePhrase(agentId?)`, `saveWakePhrase(phrase, agentId?)`.

### Speaker Identification

- **`createIdentifiedHumanTracker()`** → `IdentifiedHumanTracker`: Non-React stateful tracker for server `human.identified` control messages.
  - `human: IdentifiedHuman | null` — currently identified speaker.
  - `activeHumans: IdentifiedHuman[]` — recently active speakers in the room.
  - `snapshot()` → `IdentifiedHumanState` — immutable snapshot of `{ human, activeHumans }`.
  - `handleControl(message)` → `boolean` — processes `human.identified` messages and returns `true` when matched.
  - `clear()` — resets `human` and `activeHumans` and notifies subscribers.
  - `subscribe(listener)` → `() => void` — subscribes to state updates and returns an unsubscribe function.
- **`parseIdentifiedHumanControl(message)`** → `ParsedIdentifiedHuman`: Pure parser for a single control message (`{ matched, human, activeHumans }`).

```ts
import { createIdentifiedHumanTracker } from "@vauxr/sdk";

const tracker = createIdentifiedHumanTracker();
const unsubscribe = tracker.subscribe(({ human, activeHumans }) => {
  console.info("Speaker:", human?.name ?? "unknown", "Active:", activeHumans.length);
});
// In your onControl callback:
tracker.handleControl(message);
```

### Audio & Telemetry

- **`createWebAudioAdapter(options?: WebAudioAdapterOptions | ((pcm: Int16Array) => void), workletUrl?)`** → `WebAudioAdapter`: Default Web Audio microphone capture and PCM playback adapter (`AudioAdapter`). Pass a custom `workletUrl` if your bundler serves `@vauxr/sdk/pcm-capture.worklet.js` separately.
- **WAV encoding helpers** (pure TypeScript, 16 kHz mono PCM16):
  - `ENROLL_SAMPLE_RATE` (`16000`)
  - `downsampleTo16k(input: Float32Array, inputRate: number)` → `Float32Array`
  - `encodeWavBytes(samples: Float32Array, sampleRate: number)` → `Uint8Array`
  - `bytesToBase64(bytes: Uint8Array)` → `string`
  - `encodePcm16ToWavBase64(samples: Float32Array, sampleRate: number)` → `string`
- **`createMicHistory(now?)`** → `MicHistory`: Bounded rolling microphone telemetry buffer (`MIC_HISTORY_MS = 7500` ms) with `record(sample)`, `snapshot()`, and `subscribe(listener)`.
- **`observePlayback(pc: RTCPeerConnection, audio: HTMLAudioElement)`** & **`realtimeDiagnostics`**: Opt-in, memory-only WebRTC playback and stats diagnostics (`enable()`, `disable()`, `clear()`, `snapshot()`).

### Transports

- **`createSocket(opts: SocketOptions)`**: Low-level authenticated device WebSocket transport handling `hello`, PCM frames, push audio, text turns, client actions, and reconnect/revocation close handling.
- **`createRealtime(send)`**: Low-level WebRTC live/pipeline media controller managing `/device/webrtc/offer` signaling, warm/cold wakes, pre-roll, standby, and follow-up playback.

### Enrollment & Credentials

- **`enrollDevice(options: EnrollDeviceOptions)`** → `Promise<DeviceIdentity>`: End-to-end Ed25519 v1 enrollment flow (key generation, challenge/proof, approval polling or owner `autoApprove`, and credential redemption).
- **`recoverPendingEnrollment(options)`**: Resumes redemption if a previous enrollment was interrupted after approval.
- **`EnrollmentError`**: Typed error thrown on enrollment protocol, validation, or HTTP failures.
- **Protocol & crypto primitives**: `generateDeviceKeyPair`, `buildEnrollmentTranscript`, `signEnrollmentTranscript`, `validateEnrollmentChallenge`, `validateRedeemResponse`, `createEnrollmentPost`, `requestEnrollment`, `proveEnrollment`, `initiateEnrollment`, `approveEnrollment`, `checkEnrollmentStatus`, `redeemEnrollment`, `cancelEnrollment`, `bytesToHex`, `ENROLLMENT_TRANSCRIPT_FIELDS`.
- **Credential stores (`CredentialStore`)**:
  - `createBrowserCredentialStore(options?: BrowserCredentialStoreOptions)` — IndexedDB store with strict durability and readback verification.
  - `createMemoryCredentialStore(initial?)` — in-memory store for tests and headless runtimes.
- **Revocation helpers**:
  - `DEVICE_REVOKED_CLOSE_CODE` (`4003`)
  - `isRevocationCloseCode(code)` → `boolean`
  - `handleDeviceRevocation(options: HandleRevocationOptions)` → `Promise<RevocationResult>`
  - `createRevocationHandler(options)` — ready-to-pass `onRevoked` callback for `VauxrClient`.

## Adapters & Worklets

Pass custom `audio` or `wakeWord` adapters in `VauxrClientOptions`. If your bundler does not serve the PCM worklet beside the package module, serve `@vauxr/sdk/pcm-capture.worklet.js` as a static asset and pass its URL to `createWebAudioAdapter({}, workletUrl)`.

## Documentation

- [Vauxr Documentation](https://vauxr.ai/docs)
- [Browser Client Guide](https://github.com/vauxr-ai/vauxr/blob/develop/docs/site/browser-client.md)
- [Browser Audio Guide](https://github.com/vauxr-ai/vauxr/blob/develop/docs/site/browser-audio.md)
- [Hands-Free Wake Guide](https://github.com/vauxr-ai/vauxr/blob/develop/docs/site/browser-wake.md)
