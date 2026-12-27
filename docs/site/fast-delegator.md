# Fast Delegator plugin

Fast Delegator is a bundled Pipeline voice plugin. It answers requests it can
handle reliably and hands other permitted requests to a configured agent.

## Set up Fast Delegator

1. In **Agents → + Add Agent**, choose **Fast Delegator**.
2. In **Settings → Plugins → Fast Delegator**, choose an Ollama or
   OpenAI-compatible **Model profile** and a **Target agent** available to the
   device. Choose a different target from the Fast Delegator instance itself.
3. Select the Fast Delegator instance as the device's conversation agent.

Plugin settings are shared defaults. To override the target or system prompt
for one instance, use the owner-only
[instance settings API](api-http-settings.md#plugin-distribution-and-declared-settings).
Client actions and webhooks are optional and require owner grants.

## What gets delegated

Fast Delegator answers greetings and questions it can handle reliably. If a
permitted request needs current information, external access, personal context
it lacks, or tools it doesn't have, it tries the configured target before
declining for lack of access. A short acknowledgment means the request was
dispatched, not that it succeeded.

## Where the conversation and results go

With an enrolled OpenClaw target, direct questions and replies are saved in the
same per-device OpenClaw conversation that handles delegated requests, using the
[backend exchange shared with Live](api-transports.md#realtime-backend-exchange-internal-integration-contract).
Earlier turns are saved before the backend handles the next delegated request;
the acknowledgment need not wait for those writes. Other targets receive the
delegated request through their normal consultation path.

Fast Delegator still uses Pipeline speech, not an OpenAI Live session.

## How voice results are delivered

A delegated result is a continuation of the original conversation, not an
[unsolicited follow-up](architecture.md#asynchronous-voice-follow-up).
`ReplyOrigin` keeps delivery on the transport that accepted the turn.
On WebRTC, the acknowledgment drains before the result enters the existing TTS
pipeline as a `PipelineResultFrame`. On WebSocket, Vauxr sends normal
`0x02` reply audio before `audio.end` or during the same follow-up conversation.
Both wait for a safe gap; passive listening does not block playback.

![Fast Delegator result delivery: open Pipeline versus closed conversation](https://raw.githubusercontent.com/vauxr-ai/vauxr/develop/docs/diagrams/fast-delegator-delivery.svg)

If the conversation closes before native delivery, Vauxr can announce on the
same device connection while the route is still valid. It does not replay
interrupted native audio or send old results to a replacement conversation.
A queue receipt is not proof of delivery. WebRTC output drain and WebSocket
audio sent are transport outcomes, not proof that the listener heard the result.

See [types, instances and routing](concepts.md) for how a device selects an agent.
