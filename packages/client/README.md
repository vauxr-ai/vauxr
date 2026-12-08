# @vauxr/client

A browser-friendly TypeScript/ESM client for the Vauxr device protocol. It
provides the browser counterpart to the `vauxr_client` ESP-IDF component:
authenticated device WebSocket, Standard PCM, Live WebRTC, announcements,
follow-up, and device control. See the
[transport reference](https://github.com/vauxr-ai/vauxr/blob/develop/docs/site/api-transports.md)
for message details.

```ts
import { VauxrClient } from "@vauxr/client";

const client = new VauxrClient({
  onState: state => console.log(state),
  onTranscript: text => { transcript.textContent = text; },
  onError: error => { status.textContent = error.message; },
});
client.connect("wss://vauxr.example/device", deviceId, deviceCredential);

// Call action() from a user gesture to allow browser audio and microphone use.
wakeButton.onclick = () => { void client.action(); };
sendButton.onclick = () => client.endUtterance();
muteButton.onclick = () => client.setMicrophoneMuted(true);
powerOffButton.onclick = () => client.disconnect();
```

Supply a credential scoped to this device, **not** a console or integration
credential. Enrollment, credential storage and retry are owned by the host.
The browser companion uses its existing enrollment flow. Use HTTPS or localhost
for browser microphone and worklet access.

In Standard mode, the host decides when an utterance ends. For Live mode, call
`setMode("live")`; the offer uses the device URL's HTTP(S) origin unless
`offerUrl` is provided. Warm quiet pauses the sender, keeps the peer briefly
available for Action, and then releases it. The browser companion adds local
voice activity detection, mic mute and an optional on-device wake word.

`AudioAdapter` can replace Standard capture, PCM playback and cues;
`WakeWordAdapter` can replace wake detection. Built-in Live calls use browser
WebRTC and media APIs. Custom wake adapters must release the microphone when
their signal is aborted. No detector or speech model is bundled. The web
companion opts into locally installed English recognition only on supported
Google Chrome; if unavailable, use Action. It never falls back to hosted
speech recognition for wake.

From the repository root, run `npm ci`, then `npm test -w @vauxr/client`.
