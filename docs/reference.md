# Interface reference

This is a lookup map for current boundaries, not a second API implementation.
[Configuration](configuration.md) owns persisted schemas; [HTTP API](http-api.md)
owns HTTP routes, authorization and request/response details. Versioned source
schemas below are the field validators used by the service. Legacy Postman token examples are not
current authorization examples.

## Authority by operation

| Caller | Credential / transport | Scope and limit |
| --- | --- | --- |
| Owner browser | Same-origin HttpOnly session cookie; mutation Origin and CSRF | Management at exact configured authority; not device identity |
| Browser or physical device | Scoped device credential and assigned ID | Own device WS/media and authorized firmware reads |
| Integration | Enrolled `vx_int_` bearer credential | Allowed device/control and own agent operations; not owner management |
| Direct OpenClaw client | Gateway authentication and private signing identity | Separate outbound native gateway connection, not an integration token |
| Firmware-delivery recipient | Single-use URL capability | One exact binary, 120 seconds, one server process |

The operation allowlists are [auth/policy.py](../src/vauxr/auth/policy.py).
Credential currentness is checked separately from registry visibility. A
superseded socket may remain retained until teardown proves successful.

## Versioned provisioning contracts

| Contract | Authoritative validator | Service boundary |
| --- | --- | --- |
| Physical/browser enrollment v1 | [enrollment_schema.py](../src/vauxr/provisioning/enrollment_schema.py) | [enrollment_http.py](../src/vauxr/provisioning/enrollment_http.py) |
| Integration enrollment v1 | [integration_schema.py](../src/vauxr/provisioning/integration_schema.py) | [integration_http.py](../src/vauxr/provisioning/integration_http.py) |
| Rotation/revoke lifecycle v1 | [lifecycle_schema.py](../src/vauxr/provisioning/lifecycle_schema.py) | [lifecycle_http.py](../src/vauxr/provisioning/lifecycle_http.py) |

Enrollment approval, one-time credential delivery, durable save and ACK are
separate transitions. Do not ACK before saving. Exact request fields, proofs and
terminal states belong to these versioned validators, not an informal client
approximation. Shared rate limiting can return 429; wait before retrying. A
lost mutation response is not proof that nothing committed.

## Device and agent wire lookup

| Boundary | Representation / correlation | Authority |
| --- | --- | --- |
| Device `/device` control | JSON object in a text frame; initial scoped authentication | [protocol.py](../src/vauxr/protocol.py), [server.py](../src/vauxr/server.py) |
| Device binary audio | Type byte + unsigned 16-bit big-endian sequence + PCM; sequence wraps at 65536 | [protocol.py](../src/vauxr/protocol.py) |
| Pipeline mic | 16 kHz mono signed 16-bit PCM; `voice.start` / `voice.end` capture | [server.py](../src/vauxr/server.py) |
| Reply / announcement | Types `0x02` / `0x03`; output rate signalled separately | [pipeline.py](../src/vauxr/pipeline.py), [announcements.py](../src/vauxr/announcements.py) |
| Physical realtime startup | Nonzero 32-bit `startup_id`; `next_seq` is next 16-bit WS sequence | [startup.py](../src/vauxr/realtime/startup.py) |
| Plugin `/agent` | `agent.auth` → `agent.ready`; device/run or `requestId` correlation | [agents/server.py](../src/vauxr/agents/server.py) |

On authenticated device `hello`, firmware may include top-level `"volume": 65`.
After applying a volume change, firmware can report the new value on that same
socket with `{"type":"device.status","volume":65}`. Status uses the socket's
authenticated device identity, not a payload ID. Valid reports are JSON integers
from 0 through 100. Missing or invalid values are ignored without clearing
the previous valid report. A new socket starts unknown unless its hello reports
a value. See [device inventory](http-api.md#devices) for the HTTP projection.

For asynchronous replies, see the [follow-up frames and playback paths](site/api-transports.md#asynchronous-voice-follow-up).

Names are display metadata, never identity keys. [Architecture](site/architecture.md#realtime-cold-to-warm-handoff)
explains WS-to-RTP ordering and why transport readiness differs from provider readiness.

## Resource and timing limits

| Resource | Current implementation limit / semantics |
| --- | --- |
| Startup audio | 15 s retained audio; 20 s setup; separately calculated paced-drain deadline |
| Pipeline segment queue | Unbounded pending text; serial synthesis; cooperative abort between callbacks |
| Retired connection close | 2 s observation deadline; failed/noncooperative attempts remain retained |
| Realtime prefill | 120 ms default, constructor accepts `(0, 500]` ms; not sustained backpressure |
| Browser text turn | 120 s deadline; 32,000-character response cap; uncertain actions must not be blindly retried |

Sources: [output buffer](../src/vauxr/realtime/output_buffer.py),
[connection teardown](../src/vauxr/auth/connections.py),
[browser text chat](../src/vauxr/chat.py). These are resource limits, not latency or
exactly-once external-action promises.

## Browser credential contracts

Owner HTTP calls pass through [ownerFetch](../web-client/src/auth/api.ts), which
removes Authorization headers and sends same-origin cookies. Lifecycle client
calls intentionally omit cookies and use their scoped bearer. Browser voice
has a separately persisted identity; logging into the portal is not its enrollment.
