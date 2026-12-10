# Serve the browser PCM worklet

The browser SDK's default Web Audio adapter needs its PCM capture worklet for
Standard voice. Use HTTPS or localhost, and start capture from a user gesture
so the browser can unlock audio and ask for microphone permission. Live uses
a separate `live-preroll.worklet.js` next to the SDK module to buffer briefly
before sending audio over WebRTC. Keep that file next to the module when
serving it directly, or let your bundler include it via the module-relative URL.

The Live worklet holds up to 10 seconds of microphone audio while WebRTC
connects. After the peer is ready, the worklet drops an all-quiet buffer or
keeps about 150 ms before the first detected speech. It sends the remaining
audio in order and catches up by shortening sustained incoming quiet, based on
an adaptive noise floor. It passes audio through directly once the backlog is
empty.

In the Voice Assistant, **Show Log → Monitor** displays local microphone RMS,
noise floor, quiet threshold and queued duration. The lag indicator labels
whether the buffer is Filling, Holding, Draining or Idle. Recent readings
stay visible across tab switches; inactive microphone periods leave gaps.
When voice is powered on
and idle, calibration runs only if microphone permission is already granted.
Muting the mic or powering off stops calibration. Opening the tab never
requests permission, and its readings are not sent to the gateway.

The Web Audio adapter includes the canonical Vauxr startup chime. It does not need a separate URL or bundler configuration.

## Vite

Import the exported worklet as an asset URL. `no-inline` keeps it a separate
file even when Vite could embed it in JavaScript.

```ts
import { VauxrClient, createWebAudioAdapter } from "@vauxr/sdk";
import workletUrl from "@vauxr/sdk/pcm-capture.worklet.js?url&no-inline";

const client = new VauxrClient({ audio: createWebAudioAdapter({}, workletUrl) });
```

In TypeScript, include Vite's `vite/client` types. Ship the generated asset
alongside the rest of the production build.

## Plain static hosting

If you serve the package module and worklet together, the default adapter finds
the worklet beside the module. Otherwise, copy the installed package's
`dist/pcm-capture.worklet.js` into your static assets, serve it as JavaScript
and pass its browser URL explicitly:

```ts
import { VauxrClient, createWebAudioAdapter } from "@vauxr/sdk";

const client = new VauxrClient({
  audio: createWebAudioAdapter({}, "/assets/pcm-capture.worklet.js"),
});
```

Use the actual deployed asset path, including any app base path. Check that the
URL returns JavaScript, not the app's HTML fallback. If capture still fails,
check the browser console for worklet errors and verify the site's microphone
permission. Return to the [browser client guide](browser-client.md) for the
connection and Action flow.
