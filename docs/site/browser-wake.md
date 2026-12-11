# Add optional hands-free wake

You don't need wake detection to use voice. Connect and start Action from a
button first using the [browser client guide](browser-client.md). Keep that
button available if wake is unsupported or microphone permission is denied.

## In the Vauxr Voice Assistant

In supported Chrome, select **Hands-Free**. Both WebRTC modes select it automatically. If
Chrome offers its on-device English speech pack, click **Install English speech
pack**. Nothing downloads automatically. **Show log** reports the install
outcome; Action remains available while the download is running or if it fails.

Say **hey vauxr**, or change the phrase under **Wake phrase**. The preference
stays in the browser. The phrase must be at the start of an utterance; speech
before capture starts is not replayed to the conversation. Power off, mic mute,
and active turns pause wake detection. There is no hosted fallback.

## In an SDK app

The SDK doesn't include a detector or model. If your app provides a local
detector, pass it as the `wakeWord` option to `VauxrClient`. A
`WakeWordAdapter` implements `start({ signal, onWake, onError })`: resolve
after arming, call `onWake` on detection, and stop mic tracks and other
resources on abort. Report runtime failures with `onError` and handle startup
rejections from `armWake()`.

Arm only while powered, unmuted and ready for a new turn. Disarm during
conversation capture, reply playback and announcements; rearm when eligible
again. The default detection callback calls `action()`. Call `disarmWake()`
when leaving the eligible state or changing settings. Disconnect and mic mute
also disarm the detector. Use HTTPS or localhost and check the detector's own
browser, language and permission requirements. No cross-browser WASM detector
ships with this SDK.
